from copy import deepcopy
import sys
from unittest.mock import Mock

import pytest
from PIL import Image

from ozon_v2.adapters.seller_api import SellerApiAdapter, SellerApiError
from ozon_v2.images.media_integrity import APPROVED_SLOT_IDS
from ozon_v2.images.slideshow import build_product_slideshow
from ozon_v2.images.task_inbox import ImageTaskInbox, ImageTaskInboxError
from scripts import ozon_image_task_inbox as media_cli
from scripts.ozon_image_task_inbox import _verify_media_readback
from tests.test_image_task_inbox import write_package, grid_checkpoint, generated_media


def _build_valid_media_bundle(tmp_path):
    palette = [
        (220, 40, 40),
        (40, 200, 60),
        (40, 80, 220),
        (220, 200, 40),
        (200, 40, 200),
        (40, 200, 200),
        (230, 120, 40),
        (120, 60, 200),
    ]
    images = []
    paths = []
    for slot_id, color in zip(APPROVED_SLOT_IDS, palette, strict=True):
        p = tmp_path / f"{slot_id}.jpg"
        Image.new("RGB", (60, 80), color).save(p, format="JPEG", quality=95)
        images.append({"slot_id": slot_id, "path": str(p)})
        paths.append(p)
    slideshow = build_product_slideshow(
        paths,
        output_dir=tmp_path / "video",
        width=60,
        height=80,
        fps=6,
        hold_seconds=0.25,
        transition_seconds=0.1,
    )
    return {
        "images": images,
        "video": slideshow["video_path"],
        "video_cover": slideshow["cover_path"],
    }


@pytest.mark.parametrize(("fields", "requested_product", "error"), [
    ([], None, SellerApiError),
    ([{"kind": "video_title", "attribute_id": "7"}], None, SellerApiError),
    ([{"kind": "video_cover_image_url", "attribute_id": "8"}], None, SellerApiError),
    ([{"kind": "video_url", "attribute_id": "invalid"}], None, SellerApiError),
    ([{"kind": "video_url", "attribute_id": "21841"}], 999, ImageTaskInboxError),
])
def test_unpublishable_package_rejected_before_any_media_transfer(tmp_path, monkeypatch, fields, requested_product, error):
    bundle = _build_valid_media_bundle(tmp_path)
    inbox = Mock()
    inbox.load_in_progress.return_value = {
        "assignment": {"phase": "upload_only"},
        "store_target": {"product_id": 123, "video_template_fields": fields},
        "generated_media": bundle,
    }
    seller, gateway = Mock(), Mock()
    monkeypatch.setattr(media_cli, "ImageTaskInbox", lambda _: inbox)
    monkeypatch.setattr(media_cli, "_seller_for_media_package", lambda *args: seller)
    monkeypatch.setattr(media_cli, "CloudflareQuickTunnelMediaPublisher", lambda _: gateway)
    argv = ["media", "--runtime-root", str(tmp_path), "upload-gallery", "--package", "test"]
    if requested_product is not None:
        argv.extend(["--product-id", str(requested_product)])
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(error):
        media_cli.main()
    assert not gateway.method_calls
    assert not seller.method_calls
    inbox.record_upload_progress.assert_not_called()


def case():
    video = "https://media.example/new.mp4"
    gallery = [f"https://media.example/{slot}.png" for slot in APPROVED_SLOT_IDS]
    return dict(
        product_id=123,
        offer_id="test-offer",
        gallery_urls=gallery,
        video_url=video,
        video_template_fields=[
            {"kind": "video_url", "attribute_id": "21841"},
            {"kind": "video_cover_url", "attribute_id": "21845"},
        ],
        task={
            "items": [
                {
                    "product_id": 123,
                    "offer_id": "test-offer",
                    "status": "imported",
                    "errors": [],
                }
            ]
        },
        before={"pictures": {"primary_photo": ["https://ir.ozone.ru/s3/multimedia/old.jpg"]}},
        readback={
            "pictures": {
                "product_id": 123,
                "primary_photo": [gallery[0]],
                "photo": gallery[1:],
                "errors": [],
            },
            "attributes": {
                "id": 123,
                "attributes": [
                    {"id": aid, "values": [{"value": video}]} for aid in [21841, 21845]
                ],
            },
        },
    )


def test_accepts_processed_task_new_gallery_and_exact_video_fields():
    data = case()
    data["task"]["items"][0]["errors"] = [{"level": "ERROR_LEVEL_WARNING", "code": "marking_auto_corrected"}]
    result = _verify_media_readback(**data)
    assert result["confirmed"]
    assert result["gallery_match_mode"] == "direct_submitted_urls"
    assert result["uncertain_cdn_slots"] == []
    assert "not verified" in result["verification_scope"]


def test_rejects_all_new_unrelated_gallery_false_positive():
    data = case()
    data["readback"]["pictures"]["primary_photo"] = ["https://cdn.example/unrelated0.jpg"]
    data["readback"]["pictures"]["photo"] = [f"https://cdn.example/unrelated{i}.jpg" for i in range(1, 8)]
    result = _verify_media_readback(**data)
    assert not result["confirmed"]
    assert not result["gallery_confirmed"]
    assert result["gallery_match_mode"] == "unconfirmed"


def test_reports_uncertain_staged_cdn_without_exact_proof():
    data = case()
    cdn = [f"https://ir.ozone.ru/s3/multimedia/staged-{i}.jpg" for i in range(8)]
    data["readback"]["pictures"]["primary_photo"] = [cdn[0]]
    data["readback"]["pictures"]["photo"] = cdn[1:]
    result = _verify_media_readback(**data)
    assert not result["confirmed"]
    assert not result["gallery_confirmed"]
    assert result["gallery_match_mode"] == "uncertain_staged_cdn"
    assert result["uncertain_cdn_slots"] == list(APPROVED_SLOT_IDS)


def test_accepts_corroborated_cdn_gallery_from_picture_import():
    data = case()
    cdn = [f"https://ir.ozone.ru/s3/multimedia/fresh-{i}.jpg" for i in range(8)]
    data["readback"]["pictures"]["primary_photo"] = [cdn[0]]
    data["readback"]["pictures"]["photo"] = cdn[1:]
    data["picture_import"] = {
        "pictures": [
            {
                "product_id": 123,
                "is_primary": i == 0,
                "state": "imported",
                "url": cdn[i],
            }
            for i in range(8)
        ]
    }
    result = _verify_media_readback(**data)
    assert result["confirmed"]
    assert result["gallery_confirmed"]
    assert result["gallery_match_mode"] == "corroborated_cdn"
    assert result["uncertain_cdn_slots"] == []


@pytest.mark.parametrize("proof_mode", ["direct", "corroborated_import", "corroborated_map"])
def test_accepts_one_changed_slot_plus_stable_previously_verified_cdn_for_other_seven(proof_mode):
    data = case()
    prev_cdn = [f"https://ir.ozone.ru/s3/multimedia/v1-{slot}.jpg" for slot in APPROVED_SLOT_IDS]
    data["before"]["pictures"] = {
        "product_id": 123,
        "primary_photo": [prev_cdn[0]],
        "photo": prev_cdn[1:],
    }
    changed_idx = APPROVED_SLOT_IDS.index("detail_03")
    updated = list(prev_cdn)
    if proof_mode == "direct":
        updated[changed_idx] = data["gallery_urls"][changed_idx]
    else:
        new_cdn = "https://ir.ozone.ru/s3/multimedia/v2-detail_03.jpg"
        updated[changed_idx] = new_cdn
        if proof_mode == "corroborated_import":
            data["picture_import"] = {
                "pictures": [
                    {
                        "product_id": 123,
                        "source_url": data["gallery_urls"][changed_idx],
                        "state": "imported",
                        "url": new_cdn,
                    }
                ]
            }
        else:
            data["corroborated_slot_urls"] = {"detail_03": new_cdn}

    data["readback"]["pictures"]["primary_photo"] = [updated[0]]
    data["readback"]["pictures"]["photo"] = updated[1:]
    data["previous_verified_gallery"] = prev_cdn
    data["unchanged_slots"] = [slot for slot in APPROVED_SLOT_IDS if slot != "detail_03"]
    data["changed_slots"] = ["detail_03"]

    result = _verify_media_readback(**data)
    assert result["confirmed"]
    assert result["gallery_confirmed"]
    assert result["gallery_match_mode"] == "partial_repair_verified"
    assert result["uncertain_cdn_slots"] == []


def test_partial_repair_with_uncorroborated_changed_slot_cdn_reports_uncertain():
    data = case()
    prev_cdn = [f"https://ir.ozone.ru/s3/multimedia/v1-{slot}.jpg" for slot in APPROVED_SLOT_IDS]
    data["before"]["pictures"] = {
        "product_id": 123,
        "primary_photo": [prev_cdn[0]],
        "photo": prev_cdn[1:],
    }
    changed_idx = APPROVED_SLOT_IDS.index("detail_03")
    updated = list(prev_cdn)
    updated[changed_idx] = "https://ir.ozone.ru/s3/multimedia/v2-unproven.jpg"
    data["readback"]["pictures"]["primary_photo"] = [updated[0]]
    data["readback"]["pictures"]["photo"] = updated[1:]
    data["previous_verified_gallery"] = prev_cdn
    data["unchanged_slots"] = [slot for slot in APPROVED_SLOT_IDS if slot != "detail_03"]
    data["changed_slots"] = ["detail_03"]

    result = _verify_media_readback(**data)
    assert not result["confirmed"]
    assert not result["gallery_confirmed"]
    assert result["gallery_match_mode"] == "uncertain_staged_cdn"
    assert result["uncertain_cdn_slots"] == ["detail_03"]


def test_partial_repair_rejects_stale_changed_slot():
    data = case()
    prev_cdn = [f"https://ir.ozone.ru/s3/multimedia/v1-{slot}.jpg" for slot in APPROVED_SLOT_IDS]
    data["before"]["pictures"] = {
        "product_id": 123,
        "primary_photo": [prev_cdn[0]],
        "photo": prev_cdn[1:],
    }
    data["readback"]["pictures"]["primary_photo"] = [prev_cdn[0]]
    data["readback"]["pictures"]["photo"] = prev_cdn[1:]
    data["previous_verified_gallery"] = prev_cdn
    data["unchanged_slots"] = [slot for slot in APPROVED_SLOT_IDS if slot != "detail_03"]
    data["changed_slots"] = ["detail_03"]

    result = _verify_media_readback(**data)
    assert not result["confirmed"]
    assert not result["gallery_confirmed"]
    assert result["gallery_match_mode"] == "unconfirmed"


@pytest.mark.parametrize(("returned", "previous", "confirmed"), [
    (None, None, False),
    ("https://media.example/cover.jpg", None, True),
    ("https://ir.ozone.ru/s3/multimedia/fresh.jpg", None, True),
    ("https://ir.ozone.ru/s3/multimedia/old.jpg", "https://ir.ozone.ru/s3/multimedia/old.jpg", False),
    ("https://media.example/unrelated.jpg", None, False),
])
def test_separate_video_poster_must_be_read_back_for_its_declared_field(returned, previous, confirmed):
    data = case()
    data["video_cover_url"] = "https://media.example/cover.jpg"
    data["video_template_fields"].append({"kind": "video_cover_image_url", "attribute_id": "21899"})
    if returned:
        data["readback"]["attributes"]["attributes"].append({"id": "21899", "values": [{"value": returned}]})
    if previous:
        data["before"]["attributes"] = {"id": 123, "attributes": [{"id": "21899", "values": [{"value": previous}]}]}
    report = _verify_media_readback(**data)
    assert report["confirmed"] is confirmed
    assert report["cover_image_field_confirmed"] is confirmed
    assert _verify_media_readback(**case())["cover_image_field_confirmed"] is None


def test_accepts_flat_and_nested_complex_video_fields_with_new_ozon_cdn_asset():
    for nested in (False, True):
        data = case()
        video = "https://v-1.ozone.ru/vod/video-73/new-asset/asset_0_h264.mp4"
        fields = [{"complex_id": 100001, "id": aid, "values": [{"value": video}]}
                  for aid in (21841, 21845)]
        data["readback"]["attributes"]["attributes"] = []
        data["readback"]["attributes"]["complex_attributes"] = [{"attributes": fields}] if nested else fields
        result = _verify_media_readback(**data)
        assert result["confirmed"]
        assert result["video_match_mode"] == "new_ozon_cdn_asset"


@pytest.mark.parametrize("mutation", ["old_cdn", "unrelated_host", "different_assets", "missing_cover", "wrong_product", "pending"])
def test_complex_video_requires_fresh_shared_asset_on_matching_product(mutation):
    data = case()
    video = "https://v-1.ozone.ru/vod/video-73/new-asset/asset_0_h264.mp4"
    fields = [{"id": aid, "values": [{"value": video}]} for aid in (21841, 21845)]
    data["readback"]["attributes"]["attributes"] = []
    data["readback"]["attributes"]["complex_attributes"] = fields
    if mutation == "old_cdn":
        data["before"]["attributes"] = deepcopy(data["readback"]["attributes"])
    if mutation == "unrelated_host":
        for field in fields:
            field["values"][0]["value"] = "https://ozone.ru.example/vod/asset.mp4"
    if mutation == "different_assets":
        fields[1]["values"][0]["value"] = video.replace("new-asset", "other")
    if mutation == "missing_cover":
        fields.pop()
    if mutation == "wrong_product":
        data["readback"]["attributes"]["id"] = 999
    if mutation == "pending":
        data["task"]["items"][0]["status"] = "pending"
    assert not _verify_media_readback(**data)["confirmed"]


@pytest.mark.parametrize("mutation", ["pending", "stale", "partial", "reordered", "wrong_video", "missing_cover", "wrong_product", "error"])
def test_does_not_confuse_submission_or_stale_media_with_completion(mutation):
    data = case()
    if mutation == "pending":
        data["task"]["items"][0]["status"] = "pending"
    if mutation == "stale":
        data["before"] = deepcopy(data["readback"])
    if mutation == "partial":
        data["readback"]["pictures"]["photo"].pop()
    if mutation == "reordered":
        data["readback"]["pictures"]["photo"][0], data["readback"]["pictures"]["photo"][1] = (
            data["readback"]["pictures"]["photo"][1],
            data["readback"]["pictures"]["photo"][0],
        )
    if mutation == "wrong_video":
        data["readback"]["attributes"]["attributes"][0]["values"][0]["value"] = "https://media.example/old.mp4"
    if mutation == "missing_cover":
        data["readback"]["attributes"]["attributes"].pop()
    if mutation == "wrong_product":
        data["task"]["items"][0]["product_id"] = 999
    if mutation == "error":
        data["readback"]["pictures"]["errors"] = [{"message": "download failed"}]
    assert not _verify_media_readback(**data)["confirmed"]


def test_readback_uses_current_endpoints_and_exact_product():
    api = SellerApiAdapter()
    calls = []

    def post(path, body):
        calls.append((path, body))
        if path == "/v2/product/pictures/info":
            return {"items": [{"product_id": 99}, {"product_id": 123, "photo": ["right"]}]}
        return {"result": [{"id": 99}, {"id": 123, "attributes": []}]}

    api._post_json = post
    result = api.get_product_media_readback(123)
    assert result["pictures"]["photo"] == ["right"]
    assert calls[0] == ("/v2/product/pictures/info", {"product_id": ["123"]})
    assert calls[1][1]["filter"]["product_id"] == [123]


def test_saved_upload_task_survives_release_without_completing_package(tmp_path):
    write_package(tmp_path, "ozon-image-retry")
    inbox = ImageTaskInbox(tmp_path)
    package = inbox.claim_next()["package_id"]
    inbox.stage_grid(package, grid_checkpoint(package))
    inbox.claim_next()
    inbox.stage_media(package, generated_media(package))
    inbox.claim_next()
    inbox.record_upload_progress(package, {"ozon_video_import": {"task_id": 1234}})
    assert inbox.status()["counts"]["completed"] == 0
    inbox.release(package, "waiting for Seller API")
    resumed = inbox.claim_next()
    assert resumed["assignment"]["phase"] == "upload_only"
    assert resumed["upload_progress"]["ozon_video_import"]["task_id"] == 1234
