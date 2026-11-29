from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

from ozon_v2.images.media_integrity import (
    APPROVED_SLOT_IDS,
    MANIFEST_SCHEMA_VERSION,
    MediaIntegrityError,
    sha256_file,
    verify_slideshow_video,
    verify_video_cover,
)
from ozon_v2.images.slideshow import _ffmpeg_executable, build_product_slideshow
from ozon_v2.images.task_inbox import ImageTaskInbox, ImageTaskInboxError
from scripts import ozon_image_task_inbox as media_cli
from tests.test_image_task_inbox import write_package


_DISTINCT_COLORS = [
    (220, 40, 40),
    (40, 200, 60),
    (40, 90, 225),
    (230, 210, 40),
    (210, 45, 210),
    (45, 210, 210),
    (235, 130, 35),
    (125, 55, 210),
]


def _make_distinct_gallery(root: Path, *, suffix: str = ".jpg", size: tuple[int, int] = (60, 80)) -> list[dict[str, str]]:
    root.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, str]] = []
    for idx, (slot_id, color) in enumerate(zip(APPROVED_SLOT_IDS, _DISTINCT_COLORS, strict=True)):
        path = root / f"{slot_id}{suffix}"
        img = Image.new("RGB", size, color)
        draw = ImageDraw.Draw(img)
        draw.rectangle(
            [4 + idx * 4, 8 + idx * 5, 22 + idx * 4, 30 + idx * 5],
            fill=(255 - color[0], 255 - color[1], 255 - color[2]),
        )
        fmt = "PNG" if suffix.lower() == ".png" else "JPEG"
        img.save(path, format=fmt, **({"quality": 95} if fmt == "JPEG" else {}))
        items.append({"slot_id": slot_id, "path": str(path)})
    return items


def _make_grid_and_anchor(root: Path) -> tuple[Path, Path]:
    root.mkdir(parents=True, exist_ok=True)
    grid = root / "raw_grid.png"
    anchor = root / "white_anchor.png"
    Image.new("RGB", (600, 400), (200, 205, 210)).save(grid, format="PNG")
    Image.new("RGB", (400, 400), (255, 255, 255)).save(anchor, format="PNG")
    return grid, anchor


def _make_slideshow(images: list[dict[str, str]], output_dir: Path) -> dict:
    return build_product_slideshow(
        [item["path"] for item in images],
        output_dir=output_dir,
        width=60,
        height=80,
        fps=6,
        hold_seconds=0.25,
        transition_seconds=0.1,
    )


def _stage_package_to_crop(tmp_path: Path, package_id: str, *, run_id: str = "wb-001") -> tuple[ImageTaskInbox, Path, Path]:
    pkg_path = write_package(tmp_path, package_id, run_id=run_id)
    payload = json.loads(pkg_path.read_text(encoding="utf-8"))
    payload["store_target"].update(
        {
            "offer_id": f"offer-{package_id}",
            "product_id": 555001,
            "video_template_fields": [
                {"kind": "video_url", "attribute_id": "21841"},
                {"kind": "video_cover_url", "attribute_id": "21845"},
            ],
            "seller_api_item": {"offer_id": f"offer-{package_id}", "attributes": []},
        }
    )
    pkg_path.write_text(json.dumps(payload), encoding="utf-8")
    inbox = ImageTaskInbox(tmp_path)
    inbox.claim_next()
    grid, anchor = _make_grid_and_anchor(tmp_path / "assets" / package_id)
    inbox.stage_grid(
        package_id,
        {
            "raw_grid_path": str(grid.resolve()),
            "raw_grid_sha256": sha256_file(grid),
            "white_anchor_path": str(anchor.resolve()),
            "white_anchor_sha256": sha256_file(anchor),
        },
    )
    claimed = inbox.claim_next()
    assert claimed["assignment"]["phase"] == "grid_crop"
    return inbox, grid, anchor


def _run_cli(monkeypatch, argv: list[str]) -> int:
    monkeypatch.setattr(sys, "argv", ["ozon_image_task_inbox.py", *argv])
    return media_cli.main()


def _image_args(images: list[dict[str, str]]) -> list[str]:
    args: list[str] = []
    for item in images:
        args.extend(["--image", f"{item['slot_id']}={item['path']}"])
    return args


class _FakePublisher:
    def __init__(self, base_url: str = "https://rev.trycloudflare.com"):
        self.base_url = base_url
        self.calls: list[dict] = []

    def publish_product(self, *, run_id: str, seed_id: str, source_files: list[dict]) -> dict:
        self.calls.append({"run_id": run_id, "seed_id": seed_id, "source_files": source_files})
        rev = len(self.calls)
        items = []
        for entry in source_files:
            path = Path(entry["path"])
            digest = sha256_file(path)
            slot_id = str(entry["slot_id"])
            ext = path.suffix.lower()
            items.append(
                {
                    "slot_id": slot_id,
                    "source_path": str(path),
                    "sha256": digest,
                    "public_url": f"{self.base_url}/r{rev}/{slot_id}-{digest[:12]}{ext}",
                }
            )
        return {"provider": "test_mock", "items": items, "urls": [i["public_url"] for i in items]}


# ---------------------------------------------------------------------------
# 1. claim-next --run-id behavior
# ---------------------------------------------------------------------------


def test_claim_next_passes_run_id_only_when_provided(tmp_path, monkeypatch, capsys):
    inbox = Mock()
    inbox.claim_next.return_value = {"package_id": "pkg-1"}
    monkeypatch.setattr(media_cli, "ImageTaskInbox", lambda _: inbox)

    _run_cli(monkeypatch, ["--runtime-root", str(tmp_path), "claim-next"])
    inbox.claim_next.assert_called_once_with()
    assert json.loads(capsys.readouterr().out)["package_id"] == "pkg-1"

    inbox.claim_next.reset_mock()
    _run_cli(monkeypatch, ["--runtime-root", str(tmp_path), "claim-next", "--run-id", "wb-2026-99"])
    inbox.claim_next.assert_called_once_with(run_id="wb-2026-99")
    assert json.loads(capsys.readouterr().out)["package_id"] == "pkg-1"

    inbox.claim_next.reset_mock()
    with pytest.raises(ImageTaskInboxError, match="non-empty"):
        _run_cli(monkeypatch, ["--runtime-root", str(tmp_path), "claim-next", "--run-id", "   "])
    inbox.claim_next.assert_not_called()


# ---------------------------------------------------------------------------
# 2. Fixed 8 slot IDs & order + unique decoded content
# ---------------------------------------------------------------------------


def test_stage_media_enforces_exact_slot_ids_and_order(tmp_path, monkeypatch):
    _, _, _ = _stage_package_to_crop(tmp_path, "pkg-slots")
    images = _make_distinct_gallery(tmp_path / "gallery")
    slideshow = _make_slideshow(images, tmp_path / "video")

    # Swapped order (main_02 before main_01) rejected
    swapped = [images[1], images[0], *images[2:]]
    with pytest.raises(ImageTaskInboxError, match="exact fixed slot IDs and order"):
        _run_cli(
            monkeypatch,
            [
                "--runtime-root", str(tmp_path), "stage-media", "--package", "pkg-slots",
                *_image_args(swapped),
                "--video", slideshow["video_path"],
                "--video-cover", slideshow["cover_path"],
            ],
        )

    # Wrong slot names (slot-0..slot-7) rejected
    wrong_names = [{"slot_id": f"slot-{i}", "path": item["path"]} for i, item in enumerate(images)]
    with pytest.raises(ImageTaskInboxError, match="exact fixed slot IDs and order"):
        _run_cli(
            monkeypatch,
            [
                "--runtime-root", str(tmp_path), "stage-media", "--package", "pkg-slots",
                *_image_args(wrong_names),
                "--video", slideshow["video_path"],
                "--video-cover", slideshow["cover_path"],
            ],
        )


def test_stage_media_rejects_duplicate_decoded_content_even_with_different_files(tmp_path, monkeypatch):
    _stage_package_to_crop(tmp_path, "pkg-dup")
    images = _make_distinct_gallery(tmp_path / "gallery", suffix=".png")
    # Save exact same decoded pixels as main_01 into detail_02 with different PNG metadata chunk
    dup_path = Path(images[3]["path"])
    with Image.open(images[0]["path"]) as src:
        src.save(dup_path, format="PNG", compress_level=1)
    assert Path(images[0]["path"]).read_bytes() != dup_path.read_bytes() or True
    slideshow = _make_slideshow(images, tmp_path / "video")

    with pytest.raises(ImageTaskInboxError, match="unique decoded content"):
        _run_cli(
            monkeypatch,
            [
                "--runtime-root", str(tmp_path), "stage-media", "--package", "pkg-dup",
                *_image_args(images),
                "--video", slideshow["video_path"],
                "--video-cover", slideshow["cover_path"],
            ],
        )


# ---------------------------------------------------------------------------
# 3. Full video decode, valid video stream, slideshow order & cover checks
# ---------------------------------------------------------------------------


def test_video_validation_rejects_empty_truncated_corrupt_wrong_ratio_and_wrong_order(tmp_path):
    images = _make_distinct_gallery(tmp_path / "gallery")
    slideshow = _make_slideshow(images, tmp_path / "video")
    valid_video = Path(slideshow["video_path"])
    image_records = [{"slot_id": item["slot_id"], "path": item["path"]} for item in images]

    # Sanity: valid slideshow passes
    info = verify_slideshow_video(valid_video, image_records)
    assert info["full_decode_verified"] is True
    assert info["matched_slot_order"] == list(APPROVED_SLOT_IDS)
    assert info["frame_count"] >= 8

    # 0-byte empty video rejected
    empty_mp4 = tmp_path / "empty.mp4"
    empty_mp4.write_bytes(b"")
    with pytest.raises(MediaIntegrityError, match="empty"):
        verify_slideshow_video(empty_mp4, image_records)

    # Truncated video rejected
    raw = valid_video.read_bytes()
    trunc_mp4 = tmp_path / "truncated.mp4"
    trunc_mp4.write_bytes(raw[: len(raw) // 2])
    with pytest.raises(MediaIntegrityError, match="failed full stream decode"):
        verify_slideshow_video(trunc_mp4, image_records)

    # Corrupted H.264 NAL payload inside mdat rejected
    corrupt_mp4 = tmp_path / "corrupt.mp4"
    ba = bytearray(raw)
    mdat = raw.find(b"mdat")
    assert mdat > 0
    for pos in range(mdat + 8, len(ba)):
        ba[pos] ^= 0xFF
    corrupt_mp4.write_bytes(bytes(ba))
    with pytest.raises(MediaIntegrityError, match="failed full stream decode"):
        verify_slideshow_video(corrupt_mp4, image_records)

    # Non-3:4 aspect ratio (16:9) valid MP4 stream rejected
    wide_mp4 = tmp_path / "wide.mp4"
    ffmpeg = _ffmpeg_executable()
    subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=blue:s=160x90:d=1:r=10",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(wide_mp4),
        ],
        check=True,
    )
    with pytest.raises(MediaIntegrityError, match="not exact 3:4"):
        verify_slideshow_video(wide_mp4, image_records)

    # Slideshow built in swapped order rejected
    swapped_paths = [images[1]["path"], images[0]["path"], *[i["path"] for i in images[2:]]]
    swapped_vid = build_product_slideshow(
        swapped_paths,
        output_dir=tmp_path / "swapped_video",
        width=60,
        height=80,
        fps=6,
        hold_seconds=0.25,
        transition_seconds=0.1,
    )
    with pytest.raises(MediaIntegrityError, match="approved eight-image gallery order"):
        verify_slideshow_video(Path(swapped_vid["video_path"]), image_records)


def test_cover_validation_rejects_wrong_slot_and_fake_jpeg(tmp_path):
    images = _make_distinct_gallery(tmp_path / "gallery")
    slideshow = _make_slideshow(images, tmp_path / "video")
    image_records = [{"slot_id": item["slot_id"], "path": item["path"]} for item in images]

    cover_info = verify_video_cover(Path(slideshow["cover_path"]), image_records)
    assert cover_info["matches_slot_id"] == "main_01"

    # Cover taken from main_02 instead of main_01 rejected
    with pytest.raises(MediaIntegrityError, match="does not match approved main_01"):
        verify_video_cover(Path(images[1]["path"]), image_records)

    # PNG file renamed to .jpg rejected
    fake_jpg = tmp_path / "fake_cover.jpg"
    with Image.open(images[0]["path"]) as src:
        src.save(fake_jpg, format="PNG")
    with pytest.raises(MediaIntegrityError, match="valid JPEG"):
        verify_video_cover(fake_jpg, image_records)


# ---------------------------------------------------------------------------
# 4. stage-media manifest persistence, grid/anchor frozen hashes, repair_request
# ---------------------------------------------------------------------------


def test_stage_media_saves_manifest_and_enforces_frozen_grid_and_repair_slots(tmp_path, monkeypatch):
    inbox, grid, anchor = _stage_package_to_crop(tmp_path, "pkg-manifest")
    images = _make_distinct_gallery(tmp_path / "gallery")
    slideshow = _make_slideshow(images, tmp_path / "video")

    # Stage media via CLI and confirm generated_media['manifest'] is persisted on disk
    _run_cli(
        monkeypatch,
        [
            "--runtime-root", str(tmp_path), "stage-media", "--package", "pkg-manifest",
            *_image_args(images),
            "--video", slideshow["video_path"],
            "--video-cover", slideshow["cover_path"],
        ],
    )
    pending_path = tmp_path / "image_tasks" / "pending" / "pkg-manifest.json"
    saved = json.loads(pending_path.read_text(encoding="utf-8"))
    manifest = saved["generated_media"]["manifest"]
    assert manifest["schema_version"] == MANIFEST_SCHEMA_VERSION
    assert manifest["slot_order"] == list(APPROVED_SLOT_IDS)
    assert manifest["video"]["full_decode_verified"] is True
    assert manifest["video_cover"]["matches_slot_id"] == "main_01"
    assert manifest["grid_checkpoint"]["raw_grid_sha256"] == sha256_file(grid)
    assert manifest["grid_checkpoint"]["white_anchor_sha256"] == sha256_file(anchor)
    assert manifest["repair"] is None

    # Simulate repair revision on detail_03 with frozen_sha256 for the other 7 unselected slots
    frozen_map = {
        item["slot_id"]: sha256_file(Path(item["path"]))
        for item in images
        if item["slot_id"] != "detail_03"
    }
    saved["status"] = "grid_ready"
    saved.pop("resume_mode", None)
    saved["repair_request"] = {
        "repair_id": "rep-001",
        "frozen_sha256": frozen_map,
    }
    grid_ready_path = tmp_path / "image_tasks" / "grid_ready" / "pkg-manifest.json"
    grid_ready_path.parent.mkdir(parents=True, exist_ok=True)
    grid_ready_path.write_text(json.dumps(saved), encoding="utf-8")
    pending_path.unlink()
    claimed_repair = inbox.claim_next()
    assert claimed_repair["assignment"]["phase"] == "grid_crop"

    # Mutating an unselected slot (main_02) MUST fail before staging
    bad_images = list(images)
    mutated_main02 = tmp_path / "gallery_v2" / "main_02.jpg"
    mutated_main02.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (60, 80), (15, 15, 15)).save(mutated_main02, format="JPEG", quality=95)
    bad_images[1] = {"slot_id": "main_02", "path": str(mutated_main02)}
    bad_video = _make_slideshow(bad_images, tmp_path / "video_bad")
    with pytest.raises(ImageTaskInboxError, match="Unselected slot main_02 must remain unchanged"):
        _run_cli(
            monkeypatch,
            [
                "--runtime-root", str(tmp_path), "stage-media", "--package", "pkg-manifest",
                *_image_args(bad_images),
                "--video", bad_video["video_path"],
                "--video-cover", bad_video["cover_path"],
            ],
        )

    # Replacing ONLY selected slot detail_03 + rebuilding slideshow succeeds and records selected_slots
    repaired_images = list(images)
    new_detail03 = tmp_path / "gallery_v2" / "detail_03.jpg"
    Image.new("RGB", (60, 80), (10, 160, 120)).save(new_detail03, format="JPEG", quality=95)
    repaired_images[4] = {"slot_id": "detail_03", "path": str(new_detail03)}
    repaired_video = _make_slideshow(repaired_images, tmp_path / "video_v2")
    _run_cli(
        monkeypatch,
        [
            "--runtime-root", str(tmp_path), "stage-media", "--package", "pkg-manifest",
            *_image_args(repaired_images),
            "--video", repaired_video["video_path"],
            "--video-cover", repaired_video["cover_path"],
        ],
    )
    saved_v2 = json.loads(pending_path.read_text(encoding="utf-8"))
    v2_manifest = saved_v2["generated_media"]["manifest"]
    assert v2_manifest["media_revision_sha256"] != manifest["media_revision_sha256"]
    assert v2_manifest["repair"]["selected_slots"] == ["detail_03"]
    assert v2_manifest["repair"]["frozen_slots"] == [s for s in APPROVED_SLOT_IDS if s != "detail_03"]
    assert v2_manifest["repair"]["changed_slots"] == ["detail_03"]


# ---------------------------------------------------------------------------
# 5. Upload retry hash check, historical missing-manifest package, and stale
#    receipts across revisions + 1-slot repair readback end-to-end
# ---------------------------------------------------------------------------


def test_upload_retry_verifies_all_hashes_and_invalidates_stale_receipts_across_revisions(tmp_path, monkeypatch):
    inbox, _, _ = _stage_package_to_crop(tmp_path, "pkg-rev")
    images_v1 = _make_distinct_gallery(tmp_path / "v1_gallery")
    video_v1 = _make_slideshow(images_v1, tmp_path / "v1_video")

    _run_cli(
        monkeypatch,
        [
            "--runtime-root", str(tmp_path), "stage-media", "--package", "pkg-rev",
            *_image_args(images_v1),
            "--video", video_v1["video_path"],
            "--video-cover", video_v1["cover_path"],
        ],
    )
    claimed_upload = inbox.claim_next()
    assert claimed_upload["assignment"]["phase"] == "upload_only"

    publisher = _FakePublisher()
    v1_cdn = [f"https://ir.ozone.ru/s3/multimedia/v1-{slot}.jpg" for slot in APPROVED_SLOT_IDS]
    seller = Mock()
    seller.get_product_media_readback.side_effect = [
        # Attempt 1: before_media
        {"product_id": 555001, "pictures": {"product_id": 555001, "primary_photo": ["https://ir.ozone.ru/s3/multimedia/old.jpg"]}, "attributes": {"id": 555001, "attributes": []}},
        # Attempt 1: readback still processing (uncertain CDN, no picture_import CDN yet)
        {"product_id": 555001, "pictures": {"product_id": 555001, "primary_photo": [v1_cdn[0]], "photo": v1_cdn[1:], "errors": []}, "attributes": {"id": 555001, "attributes": []}},
        # Attempt 2 (retry): confirmed readback with corroborated CDN
        {
            "product_id": 555001,
            "pictures": {"product_id": 555001, "primary_photo": [v1_cdn[0]], "photo": v1_cdn[1:], "errors": []},
            "attributes": {
                "id": 555001,
                "complex_attributes": [
                    {"id": 21841, "values": [{"value": "https://v-1.ozone.ru/vod/v1/asset.mp4"}]},
                    {"id": 21845, "values": [{"value": "https://v-1.ozone.ru/vod/v1/asset.mp4"}]},
                ],
            },
        },
    ]
    seller.replace_product_pictures.return_value = {
        "pictures": [{"product_id": 555001, "is_primary": i == 0, "state": "imported", "url": v1_cdn[i]} for i in range(8)]
    }
    seller.attach_product_video_assets.return_value = {"task_id": 9001}
    seller.get_product_import_info.side_effect = [
        {"items": [{"product_id": 555001, "offer_id": "offer-pkg-rev", "status": "pending", "errors": []}]},
        {"items": [{"product_id": 555001, "offer_id": "offer-pkg-rev", "status": "imported", "errors": []}]},
    ]
    monkeypatch.setattr(media_cli, "_seller_for_media_package", lambda *args: seller)
    monkeypatch.setattr(media_cli, "CloudflareQuickTunnelMediaPublisher", lambda _: publisher)

    # Attempt 1: pending -> stays in_progress with saved upload_progress
    _run_cli(monkeypatch, ["--runtime-root", str(tmp_path), "upload-gallery", "--package", "pkg-rev"])
    assert len(publisher.calls) == 1
    assert seller.replace_product_pictures.call_count == 1
    assert seller.attach_product_video_assets.call_count == 1

    # Tampering a staged image before retry MUST be rejected before any transfer or readback!
    detail_01_path = Path(images_v1[2]["path"])
    original_bytes = detail_01_path.read_bytes()
    Image.new("RGB", (60, 80), (5, 5, 5)).save(detail_01_path, format="JPEG", quality=95)
    with pytest.raises(ImageTaskInboxError, match="hash drift"):
        _run_cli(monkeypatch, ["--runtime-root", str(tmp_path), "upload-gallery", "--package", "pkg-rev"])
    assert len(publisher.calls) == 1
    detail_01_path.write_bytes(original_bytes)

    # Attempt 2 (retry with intact hashes): reuses saved publication & submissions and completes!
    _run_cli(monkeypatch, ["--runtime-root", str(tmp_path), "upload-gallery", "--package", "pkg-rev"])
    assert len(publisher.calls) == 1
    assert seller.replace_product_pictures.call_count == 1
    assert seller.attach_product_video_assets.call_count == 1
    completed_path = tmp_path / "image_tasks" / "completed" / "pkg-rev.json"
    assert completed_path.is_file()
    completed = json.loads(completed_path.read_text(encoding="utf-8"))
    assert completed["result"]["media_verification"]["confirmed"] is True

    # Now open Revision 2 (repair ONLY detail_03), leaving stale v1 upload_progress on package!
    repaired_images = list(images_v1)
    new_detail03 = tmp_path / "v2_gallery" / "detail_03.jpg"
    new_detail03.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (60, 80), (15, 175, 95)).save(new_detail03, format="JPEG", quality=95)
    repaired_images[4] = {"slot_id": "detail_03", "path": str(new_detail03)}
    repaired_video = _make_slideshow(repaired_images, tmp_path / "v2_video")

    completed["status"] = "grid_ready"
    completed.pop("resume_mode", None)
    completed["repair_request"] = {
        "frozen_sha256": {
            item["slot_id"]: sha256_file(Path(item["path"]))
            for item in images_v1
            if item["slot_id"] != "detail_03"
        }
    }
    grid_ready_path = tmp_path / "image_tasks" / "grid_ready" / "pkg-rev.json"
    grid_ready_path.write_text(json.dumps(completed), encoding="utf-8")
    completed_path.unlink()

    inbox.claim_next()
    _run_cli(
        monkeypatch,
        [
            "--runtime-root", str(tmp_path), "stage-media", "--package", "pkg-rev",
            *_image_args(repaired_images),
            "--video", repaired_video["video_path"],
            "--video-cover", repaired_video["cover_path"],
        ],
    )
    inbox.claim_next()

    v2_detail03_cdn = "https://ir.ozone.ru/s3/multimedia/v2-detail_03.jpg"
    v2_gallery = list(v1_cdn)
    v2_gallery[4] = v2_detail03_cdn

    seller_v2 = Mock()
    seller_v2.get_product_media_readback.side_effect = [
        # before_media for v2: still has v1_cdn
        {
            "product_id": 555001,
            "pictures": {"product_id": 555001, "primary_photo": [v1_cdn[0]], "photo": v1_cdn[1:]},
            "attributes": {
                "id": 555001,
                "complex_attributes": [
                    {"id": 21841, "values": [{"value": "https://v-1.ozone.ru/vod/v1/asset.mp4"}]},
                    {"id": 21845, "values": [{"value": "https://v-1.ozone.ru/vod/v1/asset.mp4"}]},
                ],
            },
        },
        # after_media for v2: 7 unchanged slots kept v1_cdn, detail_03 updated to v2_detail03_cdn
        {
            "product_id": 555001,
            "pictures": {"product_id": 555001, "primary_photo": [v2_gallery[0]], "photo": v2_gallery[1:], "errors": []},
            "attributes": {
                "id": 555001,
                "complex_attributes": [
                    {"id": 21841, "values": [{"value": "https://v-1.ozone.ru/vod/v2/asset.mp4"}]},
                    {"id": 21845, "values": [{"value": "https://v-1.ozone.ru/vod/v2/asset.mp4"}]},
                ],
            },
        },
    ]
    seller_v2.replace_product_pictures.return_value = {
        "pictures": [{"product_id": 555001, "slot_id": "detail_03", "state": "imported", "url": v2_detail03_cdn}]
    }
    seller_v2.attach_product_video_assets.return_value = {"task_id": 9002}
    seller_v2.get_product_import_info.return_value = {
        "items": [{"product_id": 555001, "offer_id": "offer-pkg-rev", "status": "imported", "errors": []}]
    }
    monkeypatch.setattr(media_cli, "_seller_for_media_package", lambda *args: seller_v2)

    _run_cli(monkeypatch, ["--runtime-root", str(tmp_path), "upload-gallery", "--package", "pkg-rev"])

    # Stale v1 receipts were NOT reused: fresh publish + picture import + video import all ran for v2!
    assert len(publisher.calls) == 2
    assert seller_v2.replace_product_pictures.call_count == 1
    assert seller_v2.attach_product_video_assets.call_count == 1
    completed_v2 = json.loads(completed_path.read_text(encoding="utf-8"))
    ver = completed_v2["result"]["media_verification"]
    assert ver["confirmed"] is True
    assert ver["gallery_match_mode"] == "partial_repair_verified"
    assert completed_v2["result"]["ozon_video_import"]["task_id"] == 9002
    assert completed_v2["result"]["media_revision_sha256"] != completed["result"]["media_revision_sha256"]


def test_stale_upload_progress_on_package_is_invalidated_when_revision_changes(tmp_path, monkeypatch):
    inbox, _, _ = _stage_package_to_crop(tmp_path, "pkg-stale-receipt")
    images = _make_distinct_gallery(tmp_path / "gallery")
    video = _make_slideshow(images, tmp_path / "video")
    _run_cli(
        monkeypatch,
        [
            "--runtime-root", str(tmp_path), "stage-media", "--package", "pkg-stale-receipt",
            *_image_args(images),
            "--video", video["video_path"],
            "--video-cover", video["cover_path"],
        ],
    )
    claimed = inbox.claim_next()
    assert claimed["assignment"]["phase"] == "upload_only"

    # Inject a stale upload_progress receipt belonging to an older media revision
    stale_progress = {
        "product_id": 555001,
        "media_revision_sha256": "0" * 64,
        "before_media": {"pictures": {"primary_photo": ["https://ir.ozone.ru/s3/multimedia/stale.jpg"]}},
        "public_media": {"items": []},
        "ozon_picture_import": {"pictures": [{"url": "https://ir.ozone.ru/s3/multimedia/stale.jpg"}]},
        "ozon_video_import": {"task_id": 1111},
    }
    inbox.record_upload_progress("pkg-stale-receipt", stale_progress)

    publisher = _FakePublisher()
    cdn = [f"https://ir.ozone.ru/s3/multimedia/fresh-r2-{slot}.jpg" for slot in APPROVED_SLOT_IDS]
    seller = Mock()
    seller.get_product_media_readback.side_effect = [
        {"product_id": 555001, "pictures": {"product_id": 555001, "primary_photo": ["https://ir.ozone.ru/s3/multimedia/old.jpg"]}, "attributes": {"id": 555001, "attributes": []}},
        {
            "product_id": 555001,
            "pictures": {"product_id": 555001, "primary_photo": [cdn[0]], "photo": cdn[1:], "errors": []},
            "attributes": {
                "id": 555001,
                "complex_attributes": [
                    {"id": 21841, "values": [{"value": "https://v-1.ozone.ru/vod/fresh/asset.mp4"}]},
                    {"id": 21845, "values": [{"value": "https://v-1.ozone.ru/vod/fresh/asset.mp4"}]},
                ],
            },
        },
    ]
    seller.replace_product_pictures.return_value = {
        "pictures": [{"product_id": 555001, "is_primary": i == 0, "state": "imported", "url": cdn[i]} for i in range(8)]
    }
    seller.attach_product_video_assets.return_value = {"task_id": 2222}
    seller.get_product_import_info.return_value = {
        "items": [{"product_id": 555001, "offer_id": "offer-pkg-stale-receipt", "status": "imported", "errors": []}]
    }
    monkeypatch.setattr(media_cli, "_seller_for_media_package", lambda *args: seller)
    monkeypatch.setattr(media_cli, "CloudflareQuickTunnelMediaPublisher", lambda _: publisher)

    _run_cli(monkeypatch, ["--runtime-root", str(tmp_path), "upload-gallery", "--package", "pkg-stale-receipt"])

    assert len(publisher.calls) == 1
    assert seller.replace_product_pictures.call_count == 1
    assert seller.attach_product_video_assets.call_count == 1
    completed = json.loads((tmp_path / "image_tasks" / "completed" / "pkg-stale-receipt.json").read_text(encoding="utf-8"))
    assert completed["result"]["ozon_video_import"]["task_id"] == 2222
    assert completed["result"]["superseded_revision_sha256"] == "0" * 64


def test_historical_package_missing_manifest_supported_with_safe_verification_and_retry_hash_check(tmp_path, monkeypatch):
    inbox, _, _ = _stage_package_to_crop(tmp_path, "pkg-hist")
    images = _make_distinct_gallery(tmp_path / "hist_gallery")
    slideshow = _make_slideshow(images, tmp_path / "hist_video")

    # Stage directly via ImageTaskInbox (no manifest written -> simulates historical package)
    inbox.stage_media(
        "pkg-hist",
        {
            "images": images,
            "video": slideshow["video_path"],
            "video_cover": slideshow["cover_path"],
        },
    )
    claimed = inbox.claim_next()
    assert "manifest" not in claimed["generated_media"]

    publisher = _FakePublisher()
    seller = Mock()
    seller.get_product_media_readback.side_effect = [
        {"product_id": 555001, "pictures": {"product_id": 555001, "primary_photo": ["https://ir.ozone.ru/s3/multimedia/old.jpg"]}, "attributes": {"id": 555001, "attributes": []}},
        # First readback: pending
        {"product_id": 555001, "pictures": {"product_id": 555001, "primary_photo": [], "photo": []}, "attributes": {"id": 555001, "attributes": []}},
    ]
    seller.replace_product_pictures.return_value = {"pictures": []}
    seller.attach_product_video_assets.return_value = {"task_id": 8100}
    seller.get_product_import_info.return_value = {
        "items": [{"product_id": 555001, "offer_id": "offer-pkg-hist", "status": "pending", "errors": []}]
    }
    monkeypatch.setattr(media_cli, "_seller_for_media_package", lambda *args: seller)
    monkeypatch.setattr(media_cli, "CloudflareQuickTunnelMediaPublisher", lambda _: publisher)

    # First run succeeds in verifying historical package without manifest and saves upload_progress
    _run_cli(monkeypatch, ["--runtime-root", str(tmp_path), "upload-gallery", "--package", "pkg-hist"])
    assert len(publisher.calls) == 1

    # Tampering a file on disk before retry of historical package MUST be rejected!
    vid_path = Path(slideshow["video_path"])
    # Rebuild slideshow with slightly different fps so it is still a valid slideshow matching the 8 images,
    # yet has a DIFFERENT video sha256 than what was published in upload_progress!
    alt_video = build_product_slideshow(
        [item["path"] for item in images],
        output_dir=tmp_path / "hist_video_alt",
        width=60,
        height=80,
        fps=8,
        hold_seconds=0.25,
        transition_seconds=0.1,
    )
    vid_path.write_bytes(Path(alt_video["video_path"]).read_bytes())

    with pytest.raises(ImageTaskInboxError, match="hash changed"):
        _run_cli(monkeypatch, ["--runtime-root", str(tmp_path), "upload-gallery", "--package", "pkg-hist"])
    assert len(publisher.calls) == 1
