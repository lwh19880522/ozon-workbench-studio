from __future__ import annotations

from copy import deepcopy
from functools import partial
from io import BytesIO
import json
from pathlib import Path
import sys
from unittest.mock import Mock

from PIL import Image, ImageDraw
import pytest

from ozon_v2.images.cdn_identity import ALLOWED_CDN_HOST, verify_cdn_gallery
from ozon_v2.images.media_integrity import APPROVED_SLOT_IDS, sha256_file
from ozon_v2.images.slideshow import build_product_slideshow
from ozon_v2.images.task_inbox import ImageTaskInbox
from scripts import ozon_image_task_inbox as media_cli
from tests.test_image_task_inbox import write_package


def _create_rich_slot_image(path: Path, slot_index: int, *, size: tuple[int, int] = (180, 240)) -> Path:
    """Create a 3:4 image with rich per-slot visual structure for real CDN identity checks."""
    width, height = size
    palettes = [
        ((244, 232, 214), (36, 74, 132), (218, 72, 46)),
        ((218, 238, 232), (146, 54, 88), (44, 138, 84)),
        ((236, 224, 246), (178, 108, 32), (38, 114, 176)),
        ((246, 240, 206), (48, 112, 92), (186, 48, 96)),
        ((222, 230, 248), (124, 62, 148), (214, 132, 34)),
        ((248, 224, 224), (42, 96, 118), (94, 148, 42)),
        ((228, 244, 218), (154, 72, 44), (72, 64, 166)),
        ((232, 232, 236), (186, 56, 68), (34, 144, 148)),
    ]
    bg, primary, accent = palettes[slot_index % len(palettes)]
    image = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(image)
    band_h = height // 8
    for band in range(8):
        shift = (band - 3) * 10
        color = (
            max(0, min(255, bg[0] + shift * (1 if slot_index % 2 == 0 else -1))),
            max(0, min(255, bg[1] - shift)),
            max(0, min(255, bg[2] + (shift // 2))),
        )
        draw.rectangle((0, band * band_h, width, (band + 1) * band_h), fill=color)
    if slot_index % 4 == 0:
        draw.rounded_rectangle(
            (int(width * 0.16), int(height * 0.24), int(width * 0.84), int(height * 0.78)),
            radius=14,
            fill=primary,
            outline=(22, 24, 28),
            width=3,
        )
        draw.ellipse(
            (int(width * 0.56), int(height * 0.62), int(width * 0.90), int(height * 0.88)),
            fill=accent,
            outline=(255, 255, 255),
            width=3,
        )
    elif slot_index % 4 == 1:
        draw.polygon(
            [
                (int(width * 0.50), int(height * 0.16)),
                (int(width * 0.88), int(height * 0.76)),
                (int(width * 0.12), int(height * 0.76)),
            ],
            fill=primary,
            outline=(20, 20, 20),
        )
        draw.rectangle(
            (int(width * 0.08), int(height * 0.80), int(width * 0.92), int(height * 0.93)),
            fill=accent,
        )
    elif slot_index % 4 == 2:
        draw.ellipse(
            (int(width * 0.12), int(height * 0.20), int(width * 0.88), int(height * 0.74)),
            fill=primary,
            outline=(250, 250, 250),
            width=3,
        )
        draw.rectangle(
            (int(width * 0.18), int(height * 0.42), int(width * 0.82), int(height * 0.54)),
            fill=accent,
        )
    else:
        draw.rectangle(
            (int(width * 0.10), int(height * 0.18), int(width * 0.46), int(height * 0.84)),
            fill=primary,
            outline=(18, 18, 18),
            width=3,
        )
        draw.rectangle(
            (int(width * 0.52), int(height * 0.28), int(width * 0.90), int(height * 0.84)),
            fill=accent,
            outline=(255, 255, 255),
            width=3,
        )
    header_y = int(height * 0.04) if slot_index < 4 else int(height * 0.84)
    for bar in range(3):
        left = int(width * (0.08 + 0.04 * bar))
        right = int(width * (0.86 - 0.08 * ((bar + slot_index) % 3)))
        top = header_y + bar * 10
        draw.rectangle((left, top, right, top + 6), fill=(26, 26, 30))
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format="JPEG", quality=95)
    return path


def _make_rich_gallery(root: Path) -> list[dict[str, str]]:
    return [
        {
            "slot_id": slot_id,
            "path": str(_create_rich_slot_image(root / f"{slot_id}.jpg", idx)),
        }
        for idx, slot_id in enumerate(APPROVED_SLOT_IDS)
    ]


def _encode_cdn_variant(path: str | Path, *, size: tuple[int, int] = (150, 200), quality: int = 82) -> bytes:
    with Image.open(path) as source:
        resized = source.convert("RGB").resize(size, Image.Resampling.LANCZOS)
        buf = BytesIO()
        resized.save(buf, format="JPEG", quality=quality)
        return buf.getvalue()


class _FakePublisher:
    def __init__(self, base_url: str = "https://pub.trycloudflare.com"):
        self.base_url = base_url
        self.last_items: list[dict[str, str]] = []

    def publish_product(self, *, run_id: str, seed_id: str, source_files: list[dict]) -> dict:
        items = []
        for entry in source_files:
            path = Path(entry["path"])
            digest = sha256_file(path)
            slot_id = str(entry["slot_id"])
            items.append(
                {
                    "slot_id": slot_id,
                    "source_path": str(path),
                    "sha256": digest,
                    "public_url": f"{self.base_url}/{seed_id}/{slot_id}-{digest[:10]}{path.suffix.lower()}",
                }
            )
        self.last_items = items
        return {"provider": "test_mock", "items": items, "urls": [i["public_url"] for i in items]}


def _run_cli(monkeypatch, argv: list[str]) -> int:
    monkeypatch.setattr(sys, "argv", ["ozon_image_task_inbox.py", *argv])
    return media_cli.main()


def _stage_package_for_upload(tmp_path: Path, monkeypatch, package_id: str) -> tuple[ImageTaskInbox, list[dict[str, str]]]:
    pkg_path = write_package(tmp_path, package_id, run_id="wb-cdn")
    payload = json.loads(pkg_path.read_text(encoding="utf-8"))
    payload["store_target"].update(
        {
            "offer_id": f"offer-{package_id}",
            "product_id": 777001,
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
    assets_dir = tmp_path / "assets" / package_id
    assets_dir.mkdir(parents=True, exist_ok=True)
    grid = assets_dir / "raw_grid.png"
    anchor = assets_dir / "white_anchor.png"
    Image.new("RGB", (600, 400), (200, 205, 210)).save(grid, format="PNG")
    Image.new("RGB", (400, 400), (255, 255, 255)).save(anchor, format="PNG")
    inbox.stage_grid(
        package_id,
        {
            "raw_grid_path": str(grid.resolve()),
            "raw_grid_sha256": sha256_file(grid),
            "white_anchor_path": str(anchor.resolve()),
            "white_anchor_sha256": sha256_file(anchor),
        },
    )
    inbox.claim_next()

    images = _make_rich_gallery(tmp_path / "gallery" / package_id)
    slideshow = build_product_slideshow(
        [item["path"] for item in images],
        output_dir=tmp_path / "video" / package_id,
        width=60,
        height=80,
        fps=6,
        hold_seconds=0.25,
        transition_seconds=0.1,
    )
    image_args: list[str] = []
    for item in images:
        image_args.extend(["--image", f"{item['slot_id']}={item['path']}"])
    _run_cli(
        monkeypatch,
        [
            "--runtime-root",
            str(tmp_path),
            "stage-media",
            "--package",
            package_id,
            *image_args,
            "--video",
            slideshow["video_path"],
            "--video-cover",
            slideshow["cover_path"],
        ],
    )
    claimed = inbox.claim_next()
    assert claimed["assignment"]["phase"] == "upload_only"
    return inbox, images


def _make_base_helper_case(tmp_path: Path) -> dict:
    source_files = _make_rich_gallery(tmp_path / "gallery")
    gallery_urls = [f"https://pub.trycloudflare.com/seed/{slot}.jpg" for slot in APPROVED_SLOT_IDS]
    cdn_urls = [f"https://{ALLOWED_CDN_HOST}/s3/multimedia-1/c1000/new-{slot}.jpg" for slot in APPROVED_SLOT_IDS]
    video_url = "https://pub.trycloudflare.com/seed/video.mp4"
    return {
        "product_id": 777001,
        "offer_id": "offer-cdn",
        "gallery_urls": gallery_urls,
        "source_files": source_files,
        "video_url": video_url,
        "video_template_fields": [
            {"kind": "video_url", "attribute_id": "21841"},
            {"kind": "video_cover_url", "attribute_id": "21845"},
        ],
        "task": {
            "items": [
                {
                    "product_id": 777001,
                    "offer_id": "offer-cdn",
                    "status": "imported",
                    "errors": [],
                }
            ]
        },
        "before": {
            "pictures": {
                "product_id": 777001,
                "primary_photo": [f"https://{ALLOWED_CDN_HOST}/s3/multimedia-1/old-0.jpg"],
                "photo": [f"https://{ALLOWED_CDN_HOST}/s3/multimedia-1/old-{i}.jpg" for i in range(1, 8)],
            },
            "attributes": {"id": 777001, "attributes": []},
        },
        "readback": {
            "pictures": {
                "product_id": 777001,
                "primary_photo": [cdn_urls[0]],
                "photo": cdn_urls[1:],
                "errors": [],
            },
            "attributes": {
                "id": 777001,
                "attributes": [
                    {"id": 21841, "values": [{"value": video_url}]},
                    {"id": 21845, "values": [{"value": video_url}]},
                ],
            },
        },
        "picture_import": {
            "pictures": [
                {
                    "product_id": 777001,
                    "is_primary": i == 0,
                    "state": "uploaded",
                    "url": gallery_urls[i],
                }
                for i in range(8)
            ]
        },
        "expected_slot_ids": APPROVED_SLOT_IDS,
    }


def test_upload_gallery_cli_confirms_all_eight_ir_ozone_replacements_via_cdn_fallback(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    _, images = _stage_package_for_upload(tmp_path, monkeypatch, "pkg-cdn-ok")
    publisher = _FakePublisher()
    cdn_urls = [f"https://{ALLOWED_CDN_HOST}/s3/multimedia-1-u/c1000/slot-{idx}.jpg" for idx in range(8)]
    cdn_bytes = {
        cdn_urls[idx]: _encode_cdn_variant(images[idx]["path"])
        for idx in range(8)
    }

    seller = Mock()
    seller.replace_product_pictures.side_effect = lambda *, product_id, images: {
        "pictures": [
            {
                "product_id": product_id,
                "is_primary": idx == 0,
                "state": "uploaded",
                "url": url,
            }
            for idx, url in enumerate(images)
        ]
    }
    seller.attach_product_video_assets.return_value = {"task_id": 41001}
    seller.get_product_import_info.return_value = {
        "items": [{"product_id": 777001, "offer_id": "offer-pkg-cdn-ok", "status": "imported", "errors": []}]
    }
    seller.get_product_media_readback.side_effect = [
        {
            "product_id": 777001,
            "pictures": {"product_id": 777001, "primary_photo": [f"https://{ALLOWED_CDN_HOST}/s3/old.jpg"]},
            "attributes": {"id": 777001, "attributes": []},
        },
        {
            "product_id": 777001,
            "pictures": {
                "product_id": 777001,
                "primary_photo": [cdn_urls[0]],
                "photo": cdn_urls[1:],
                "errors": [],
            },
            "attributes": {
                "id": 777001,
                "complex_attributes": [
                    {"id": 21841, "values": [{"value": "https://v-1.ozone.ru/vod/cdn-ok/asset.mp4"}]},
                    {"id": 21845, "values": [{"value": "https://v-1.ozone.ru/vod/cdn-ok/asset.mp4"}]},
                ],
            },
        },
    ]

    fetched_urls: list[str] = []

    def fake_fetch(url: str) -> bytes:
        fetched_urls.append(url)
        return cdn_bytes[url]

    monkeypatch.setattr(media_cli, "_seller_for_media_package", lambda *args: seller)
    monkeypatch.setattr(media_cli, "CloudflareQuickTunnelMediaPublisher", lambda _: publisher)
    monkeypatch.setattr(
        media_cli,
        "verify_cdn_gallery",
        partial(verify_cdn_gallery, fetch_bytes=fake_fetch),
    )
    capsys.readouterr()

    exit_code = _run_cli(monkeypatch, ["--runtime-root", str(tmp_path), "upload-gallery", "--package", "pkg-cdn-ok"])
    assert exit_code == 0
    assert fetched_urls == cdn_urls

    completed_path = tmp_path / "image_tasks" / "completed" / "pkg-cdn-ok.json"
    assert completed_path.is_file()
    completed = json.loads(completed_path.read_text(encoding="utf-8"))
    verification = completed["result"]["media_verification"]
    assert verification["confirmed"] is True
    assert verification["gallery_confirmed"] is True
    assert verification["gallery_match_mode"] == "corroborated_cdn"
    assert verification["uncertain_cdn_slots"] == []


def test_upload_gallery_cli_keeps_wrong_or_swapped_cdn_gallery_pending(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    _, images = _stage_package_for_upload(tmp_path, monkeypatch, "pkg-cdn-wrong")
    publisher = _FakePublisher()
    cdn_urls = [f"https://{ALLOWED_CDN_HOST}/s3/multimedia-1-u/c1000/wrong-{idx}.jpg" for idx in range(8)]
    # Swap slot 0 and slot 1 content; slots 2..7 match their expected local files.
    cdn_bytes = {
        cdn_urls[0]: _encode_cdn_variant(images[1]["path"]),
        cdn_urls[1]: _encode_cdn_variant(images[0]["path"]),
        **{cdn_urls[idx]: _encode_cdn_variant(images[idx]["path"]) for idx in range(2, 8)},
    }

    seller = Mock()
    seller.replace_product_pictures.side_effect = lambda *, product_id, images: {
        "pictures": [
            {
                "product_id": product_id,
                "is_primary": idx == 0,
                "state": "uploaded",
                "url": url,
            }
            for idx, url in enumerate(images)
        ]
    }
    seller.attach_product_video_assets.return_value = {"task_id": 41002}
    seller.get_product_import_info.return_value = {
        "items": [{"product_id": 777001, "offer_id": "offer-pkg-cdn-wrong", "status": "imported", "errors": []}]
    }
    seller.get_product_media_readback.side_effect = [
        {
            "product_id": 777001,
            "pictures": {"product_id": 777001, "primary_photo": [f"https://{ALLOWED_CDN_HOST}/s3/old.jpg"]},
            "attributes": {"id": 777001, "attributes": []},
        },
        {
            "product_id": 777001,
            "pictures": {
                "product_id": 777001,
                "primary_photo": [cdn_urls[0]],
                "photo": cdn_urls[1:],
                "errors": [],
            },
            "attributes": {
                "id": 777001,
                "complex_attributes": [
                    {"id": 21841, "values": [{"value": "https://v-1.ozone.ru/vod/cdn-wrong/asset.mp4"}]},
                    {"id": 21845, "values": [{"value": "https://v-1.ozone.ru/vod/cdn-wrong/asset.mp4"}]},
                ],
            },
        },
    ]

    monkeypatch.setattr(media_cli, "_seller_for_media_package", lambda *args: seller)
    monkeypatch.setattr(media_cli, "CloudflareQuickTunnelMediaPublisher", lambda _: publisher)
    monkeypatch.setattr(
        media_cli,
        "verify_cdn_gallery",
        partial(verify_cdn_gallery, fetch_bytes=lambda url: cdn_bytes[url]),
    )
    capsys.readouterr()

    exit_code = _run_cli(monkeypatch, ["--runtime-root", str(tmp_path), "upload-gallery", "--package", "pkg-cdn-wrong"])
    assert exit_code == 0
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "awaiting_media_confirmation"
    assert output["verification"]["confirmed"] is False
    assert output["verification"]["gallery_confirmed"] is False
    assert output["verification"]["uncertain_cdn_slots"] == ["main_01", "main_02"]
    assert not (tmp_path / "image_tasks" / "completed" / "pkg-cdn-wrong.json").exists()
    assert (tmp_path / "image_tasks" / "in_progress" / "pkg-cdn-wrong.json").is_file()


def test_upload_gallery_cli_direct_urls_do_not_trigger_cdn_fetch(tmp_path: Path, monkeypatch, capsys) -> None:
    _stage_package_for_upload(tmp_path, monkeypatch, "pkg-direct")
    publisher = _FakePublisher()
    submitted_gallery: list[str] = []

    def fake_replace(*, product_id: int, images: list[str]) -> dict:
        submitted_gallery[:] = list(images)
        return {
            "pictures": [
                {"product_id": product_id, "is_primary": idx == 0, "state": "uploaded", "url": url}
                for idx, url in enumerate(images)
            ]
        }

    seller = Mock()
    seller.replace_product_pictures.side_effect = fake_replace
    seller.attach_product_video_assets.return_value = {"task_id": 41003}
    seller.get_product_import_info.return_value = {
        "items": [{"product_id": 777001, "offer_id": "offer-pkg-direct", "status": "imported", "errors": []}]
    }
    readback_calls = 0

    def fake_readback(product_id: int) -> dict:
        nonlocal readback_calls
        readback_calls += 1
        if readback_calls == 1:
            return {
                "product_id": product_id,
                "pictures": {"product_id": product_id, "primary_photo": [f"https://{ALLOWED_CDN_HOST}/s3/old.jpg"]},
                "attributes": {"id": product_id, "attributes": []},
            }
        video_url = next(item["public_url"] for item in publisher.last_items if item["slot_id"] == "slideshow_video")
        return {
            "product_id": product_id,
            "pictures": {
                "product_id": product_id,
                "primary_photo": [submitted_gallery[0]],
                "photo": submitted_gallery[1:],
                "errors": [],
            },
            "attributes": {
                "id": product_id,
                "attributes": [
                    {"id": 21841, "values": [{"value": video_url}]},
                    {"id": 21845, "values": [{"value": video_url}]},
                ],
            },
        }

    seller.get_product_media_readback.side_effect = fake_readback

    def forbid_cdn_verifier(*args, **kwargs):
        raise AssertionError("Direct submitted URLs must never trigger CDN verification.")

    monkeypatch.setattr(media_cli, "_seller_for_media_package", lambda *args: seller)
    monkeypatch.setattr(media_cli, "CloudflareQuickTunnelMediaPublisher", lambda _: publisher)
    monkeypatch.setattr(media_cli, "verify_cdn_gallery", forbid_cdn_verifier)
    capsys.readouterr()

    exit_code = _run_cli(monkeypatch, ["--runtime-root", str(tmp_path), "upload-gallery", "--package", "pkg-direct"])
    assert exit_code == 0
    completed = json.loads((tmp_path / "image_tasks" / "completed" / "pkg-direct.json").read_text(encoding="utf-8"))
    assert completed["result"]["media_verification"]["confirmed"] is True
    assert completed["result"]["media_verification"]["gallery_match_mode"] == "direct_submitted_urls"


def test_partial_subset_checks_only_unconfirmed_slot_against_full_eight_slot_references(tmp_path: Path) -> None:
    data = _make_base_helper_case(tmp_path)
    prev_cdn = [f"https://{ALLOWED_CDN_HOST}/s3/multimedia-1/v1-{slot}.jpg" for slot in APPROVED_SLOT_IDS]
    changed_idx = APPROVED_SLOT_IDS.index("detail_03")
    new_detail03_url = f"https://{ALLOWED_CDN_HOST}/s3/multimedia-1/v2-detail_03.jpg"
    updated = list(prev_cdn)
    updated[changed_idx] = new_detail03_url

    data["before"]["pictures"]["primary_photo"] = [prev_cdn[0]]
    data["before"]["pictures"]["photo"] = prev_cdn[1:]
    data["readback"]["pictures"]["primary_photo"] = [updated[0]]
    data["readback"]["pictures"]["photo"] = updated[1:]
    data["previous_verified_gallery"] = prev_cdn
    data["unchanged_slots"] = [slot for slot in APPROVED_SLOT_IDS if slot != "detail_03"]
    data["changed_slots"] = ["detail_03"]

    observed_calls: list[dict] = []
    matching_bytes = _encode_cdn_variant(data["source_files"][changed_idx]["path"])

    def recording_verifier(current_urls, source_paths, *, reference_paths=None):
        observed_calls.append(
            {
                "current_urls": list(current_urls),
                "source_paths": list(source_paths),
                "reference_paths": list(reference_paths) if reference_paths is not None else None,
            }
        )
        return verify_cdn_gallery(
            current_urls,
            source_paths,
            reference_paths=reference_paths,
            fetch_bytes=lambda _url: matching_bytes,
        )

    result = media_cli._verify_upload_readback_with_cdn_fallback(
        **data,
        cdn_gallery_verifier=recording_verifier,
    )
    assert result["confirmed"] is True
    assert result["gallery_match_mode"] == "partial_repair_verified"
    assert len(observed_calls) == 1
    assert observed_calls[0]["current_urls"] == [new_detail03_url]
    assert observed_calls[0]["source_paths"] == [data["source_files"][changed_idx]["path"]]
    assert observed_calls[0]["reference_paths"] == [item["path"] for item in data["source_files"]]

    # Ambiguity / wrong-slot content against full 8-slot reference gallery must reject and remain pending.
    wrong_slot_bytes = _encode_cdn_variant(data["source_files"][1]["path"])
    rejected = media_cli._verify_upload_readback_with_cdn_fallback(
        **data,
        cdn_gallery_verifier=partial(verify_cdn_gallery, fetch_bytes=lambda _url: wrong_slot_bytes),
    )
    assert rejected["confirmed"] is False
    assert rejected["gallery_confirmed"] is False
    assert rejected["uncertain_cdn_slots"] == ["detail_03"]


@pytest.mark.parametrize(
    "case_name",
    [
        "direct_submitted_urls",
        "already_corroborated_cdn_receipt",
        "pending_import_task",
        "wrong_task_product",
        "wrong_readback_pictures_product",
        "wrong_readback_attributes_product",
        "pending_video",
        "missing_picture_receipt",
        "empty_picture_receipt",
        "pending_picture_receipt",
        "wrong_product_picture_receipt",
        "mismatched_urls_picture_receipt",
        "extra_entry_picture_receipt",
        "picture_receipt_with_errors",
        "irrelevant_host",
        "non_ir_ozone_subdomain",
        "sub_ir_ozone_host",
        "credentialed_ir_ozone_url",
        "mixed_ir_and_unrelated_host",
        "stale_gallery",
    ],
)
def test_non_eligible_or_already_confirmed_cases_never_trigger_cdn_fetch(tmp_path: Path, case_name: str) -> None:
    data = _make_base_helper_case(tmp_path)
    expected_confirmed = False

    if case_name == "direct_submitted_urls":
        data["readback"]["pictures"]["primary_photo"] = [data["gallery_urls"][0]]
        data["readback"]["pictures"]["photo"] = data["gallery_urls"][1:]
        expected_confirmed = True
    elif case_name == "already_corroborated_cdn_receipt":
        cdn_urls = [data["readback"]["pictures"]["primary_photo"][0], *data["readback"]["pictures"]["photo"]]
        for idx, entry in enumerate(data["picture_import"]["pictures"]):
            entry["url"] = cdn_urls[idx]
        expected_confirmed = True
    elif case_name == "pending_import_task":
        data["task"]["items"][0]["status"] = "pending"
    elif case_name == "wrong_task_product":
        data["task"]["items"][0]["product_id"] = 999999
    elif case_name == "wrong_readback_pictures_product":
        data["readback"]["pictures"]["product_id"] = 999999
    elif case_name == "wrong_readback_attributes_product":
        data["readback"]["attributes"]["id"] = 999999
    elif case_name == "pending_video":
        data["readback"]["attributes"]["attributes"] = []
    elif case_name == "missing_picture_receipt":
        data["picture_import"] = None
    elif case_name == "empty_picture_receipt":
        data["picture_import"] = {"pictures": []}
    elif case_name == "pending_picture_receipt":
        data["picture_import"]["pictures"][3]["state"] = "pending"
    elif case_name == "wrong_product_picture_receipt":
        for entry in data["picture_import"]["pictures"]:
            entry["product_id"] = 999999
    elif case_name == "mismatched_urls_picture_receipt":
        pics = data["picture_import"]["pictures"]
        pics[0]["url"], pics[1]["url"] = pics[1]["url"], pics[0]["url"]
    elif case_name == "extra_entry_picture_receipt":
        data["picture_import"]["pictures"].append(
            {"product_id": 999999, "is_primary": False, "state": "failed", "url": "https://evil.example/x.jpg"}
        )
    elif case_name == "picture_receipt_with_errors":
        data["picture_import"]["errors"] = [{"message": "partial import error"}]
    elif case_name == "irrelevant_host":
        data["readback"]["pictures"]["primary_photo"] = ["https://evil.example/0.jpg"]
        data["readback"]["pictures"]["photo"] = [f"https://evil.example/{i}.jpg" for i in range(1, 8)]
    elif case_name == "non_ir_ozone_subdomain":
        data["readback"]["pictures"]["primary_photo"] = ["https://cdn.ozone.ru/s3/multimedia/0.jpg"]
        data["readback"]["pictures"]["photo"] = [f"https://cdn.ozone.ru/s3/multimedia/{i}.jpg" for i in range(1, 8)]
    elif case_name == "sub_ir_ozone_host":
        data["readback"]["pictures"]["primary_photo"] = [f"https://sub.{ALLOWED_CDN_HOST}/s3/multimedia/0.jpg"]
    elif case_name == "credentialed_ir_ozone_url":
        data["readback"]["pictures"]["primary_photo"] = [f"https://user:pass@{ALLOWED_CDN_HOST}/s3/multimedia/0.jpg"]
    elif case_name == "mixed_ir_and_unrelated_host":
        data["readback"]["pictures"]["photo"][-1] = "https://evil.example/unrelated.jpg"
    elif case_name == "stale_gallery":
        data["readback"]["pictures"] = deepcopy(data["before"]["pictures"])
        data["readback"]["pictures"]["errors"] = []

    calls = 0

    def forbid_verifier(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise AssertionError(f"CDN verifier must not be called for case {case_name!r}")

    result = media_cli._verify_upload_readback_with_cdn_fallback(
        **data,
        cdn_gallery_verifier=forbid_verifier,
    )
    assert calls == 0
    assert result["confirmed"] is expected_confirmed


def test_cdn_transport_failure_remains_pending_without_raising(tmp_path: Path) -> None:
    data = _make_base_helper_case(tmp_path)

    def failing_fetch(_url: str) -> bytes:
        raise TimeoutError("simulated CDN timeout")

    result = media_cli._verify_upload_readback_with_cdn_fallback(
        **data,
        cdn_gallery_verifier=partial(verify_cdn_gallery, fetch_bytes=failing_fetch),
    )
    assert result["confirmed"] is False
    assert result["gallery_confirmed"] is False
    assert result["uncertain_cdn_slots"] == list(APPROVED_SLOT_IDS)
