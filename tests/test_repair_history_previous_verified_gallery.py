from __future__ import annotations

from copy import deepcopy

from ozon_v2.images.media_integrity import (
    APPROVED_SLOT_IDS,
    extract_previous_verified_gallery,
    reconcile_upload_progress,
    verify_media_readback,
)


def _sha(ch: str) -> str:
    return ch * 64


def _verified_receipt(
    *,
    product_id: int,
    cdn_urls: list[str],
    confirmed: bool = True,
    gallery_match_mode: str = "corroborated_cdn",
) -> dict:
    return {
        "product_id": product_id,
        "media_revision_sha256": _sha("a"),
        "media_ready_at": "2026-11-29T01:00:00+00:00",
        "ozon_picture_import": {"result": {"pictures": len(cdn_urls)}},
        "ozon_video_import": {"task_id": 7001},
        "media_readback": {
            "product_id": product_id,
            "pictures": {
                "product_id": product_id,
                "primary_photo": cdn_urls[:1],
                "photo": cdn_urls[1:],
                "errors": [],
            },
        },
        "media_verification": {
            "confirmed": confirmed,
            "gallery_confirmed": confirmed,
            "gallery_match_mode": gallery_match_mode,
        },
    }


def _ui_requeued_package(
    *,
    product_id: int = 900101,
    repaired_slot: str = "detail_03",
    prior_receipt: dict | None = None,
    prior_upload_progress: dict | None = None,
    prior_revision: int = 1,
    next_revision: int = 2,
    extra_history: list[dict] | None = None,
) -> dict:
    """Matches exact current page data shape produced by request_bound_package_repairs."""
    frozen_sha256 = {
        slot_id: _sha(str(idx + 1))
        for idx, slot_id in enumerate(APPROVED_SLOT_IDS)
        if slot_id != repaired_slot
    }
    requested_at = "2026-11-29T02:00:00+00:00"
    feedback = [
        {
            "slot_id": repaired_slot,
            "issue_code": "composition",
            "note": "adjust framing",
            "requested_at": requested_at,
        }
    ]
    history_entry = {
        "revision": prior_revision,
        "requested_at": requested_at,
        "previous_status": "completed",
        "previous_resume_mode": "upload_only",
        "completed_at": "2026-11-29T01:05:00+00:00",
        "media_ready_at": "2026-11-29T01:00:00+00:00",
        "awaiting_product_since": None,
        "result": deepcopy(prior_receipt),
        "upload_progress": deepcopy(prior_upload_progress),
        "upload_checked_at": "2026-11-29T01:05:00+00:00",
        "review_approval": None,
        "repaired_media_approval": None,
        "generated_media": {
            "images": [{"slot_id": slot, "path": f"/tmp/{slot}.jpg"} for slot in APPROVED_SLOT_IDS],
            "video": "/tmp/slideshow.mp4",
            "video_cover": "/tmp/cover.jpg",
        },
        "slot_ids": [repaired_slot],
        "frozen_sha256": dict(frozen_sha256),
        "feedback": deepcopy(feedback),
    }
    repair_history = list(extra_history or [])
    repair_history.append(history_entry)

    # Note: request_bound_package_repairs pops result and upload_progress from current package.
    return {
        "package_id": "ozon-image-wb-001-seed-alpha",
        "run_id": "wb-001",
        "seed_id": "seed-alpha",
        "status": "pending",
        "resume_mode": "upload_only",
        "media_revision": next_revision,
        "media_ready_at": "2026-11-29T02:30:00+00:00",
        "store_target": {
            "product_id": product_id,
            "offer_id": "offer-seed-alpha",
        },
        "repair_history": repair_history,
        "repair_request": {
            "slot_ids": [repaired_slot],
            "frozen_sha256": dict(frozen_sha256),
            "feedback": deepcopy(feedback),
            "requested_at": requested_at,
            "revision": next_revision,
            "require_explicit_approval": True,
        },
    }


def _verified_media_stub(repaired_slot: str = "detail_03") -> dict:
    image_records = [
        {"slot_id": slot_id, "sha256": _sha("f" if slot_id == repaired_slot else str(idx + 1))}
        for idx, slot_id in enumerate(APPROVED_SLOT_IDS)
    ]
    return {
        "media_revision_sha256": _sha("b"),
        "has_stored_manifest": True,
        "image_records": image_records,
        "video_info": {"sha256": _sha("c")},
        "cover_info": {"sha256": _sha("d")},
        "repair_info": {
            "frozen_slots": [s for s in APPROVED_SLOT_IDS if s != repaired_slot],
            "selected_slots": [repaired_slot],
        },
    }


def _run_mixed_readback_verification(
    *,
    package: dict,
    product_id: int,
    v1_cdn: list[str],
    repaired_slot: str = "detail_03",
) -> dict:
    _, readback_context = reconcile_upload_progress(
        package,
        product_id=product_id,
        verified_media=_verified_media_stub(repaired_slot=repaired_slot),
    )
    gallery_urls = [f"https://media.example/rev2/{slot}.jpg" for slot in APPROVED_SLOT_IDS]
    changed_idx = APPROVED_SLOT_IDS.index(repaired_slot)
    v2_new_cdn = f"https://ir.ozone.ru/s3/multimedia/v2-{repaired_slot}.jpg"
    actual_gallery = list(v1_cdn)
    actual_gallery[changed_idx] = v2_new_cdn

    return verify_media_readback(
        product_id=product_id,
        offer_id="offer-seed-alpha",
        task={
            "items": [
                {
                    "product_id": product_id,
                    "offer_id": "offer-seed-alpha",
                    "status": "imported",
                    "errors": [],
                }
            ]
        },
        before={
            "pictures": {
                "product_id": product_id,
                "primary_photo": [v1_cdn[0]],
                "photo": v1_cdn[1:],
            },
            "attributes": {
                "id": product_id,
                "complex_attributes": [
                    {"id": 21841, "values": [{"value": "https://v-1.ozone.ru/vod/v1/asset.mp4"}]},
                    {"id": 21845, "values": [{"value": "https://v-1.ozone.ru/vod/v1/asset.mp4"}]},
                ],
            },
        },
        readback={
            "pictures": {
                "product_id": product_id,
                "primary_photo": [actual_gallery[0]],
                "photo": actual_gallery[1:],
                "errors": [],
            },
            "attributes": {
                "id": product_id,
                "complex_attributes": [
                    {"id": 21841, "values": [{"value": "https://v-1.ozone.ru/vod/v2/asset.mp4"}]},
                    {"id": 21845, "values": [{"value": "https://v-1.ozone.ru/vod/v2/asset.mp4"}]},
                ],
            },
        },
        gallery_urls=gallery_urls,
        video_url="https://media.example/rev2/slideshow.mp4",
        video_template_fields=[
            {"kind": "video_url", "attribute_id": "21841"},
            {"kind": "video_cover_url", "attribute_id": "21845"},
        ],
        picture_import={
            "pictures": [
                {
                    "product_id": product_id,
                    "source_url": gallery_urls[changed_idx],
                    "state": "imported",
                    "url": v2_new_cdn,
                }
            ]
        },
        expected_slot_ids=APPROVED_SLOT_IDS,
        unchanged_slots=readback_context["unchanged_slots"],
        changed_slots=readback_context["changed_slots"],
        previous_verified_gallery=readback_context["previous_verified_gallery"],
    )


def test_repair_history_extracts_previous_verified_gallery_and_confirms_mixed_7_plus_1():
    product_id = 900101
    v1_cdn = [f"https://ir.ozone.ru/s3/multimedia/v1-{slot}.jpg" for slot in APPROVED_SLOT_IDS]
    prior = _verified_receipt(product_id=product_id, cdn_urls=v1_cdn, confirmed=True)
    package = _ui_requeued_package(
        product_id=product_id,
        repaired_slot="detail_03",
        prior_receipt=prior,
        prior_upload_progress=prior,
        prior_revision=1,
        next_revision=2,
    )

    assert "result" not in package
    assert "upload_progress" not in package
    assert extract_previous_verified_gallery(package, product_id=product_id) == v1_cdn

    verification = _run_mixed_readback_verification(
        package=package,
        product_id=product_id,
        v1_cdn=v1_cdn,
        repaired_slot="detail_03",
    )
    assert verification["confirmed"] is True
    assert verification["gallery_confirmed"] is True
    assert verification["gallery_match_mode"] == "partial_repair_verified"
    assert verification["uncertain_cdn_slots"] == []
    by_slot = {row["slot_id"]: row["status"] for row in verification["gallery_slot_verifications"]}
    assert by_slot["detail_03"] == "corroborated_cdn"
    for slot_id in APPROVED_SLOT_IDS:
        if slot_id != "detail_03":
            assert by_slot[slot_id] == "stable_previous_verified_cdn"


def test_repair_history_uses_upload_progress_when_result_is_none():
    product_id = 900101
    v1_cdn = [f"https://ir.ozone.ru/s3/multimedia/v1-{slot}.jpg" for slot in APPROVED_SLOT_IDS]
    prior = _verified_receipt(product_id=product_id, cdn_urls=v1_cdn, confirmed=True)
    package = _ui_requeued_package(
        product_id=product_id,
        prior_receipt=None,
        prior_upload_progress=prior,
        prior_revision=1,
        next_revision=2,
    )

    assert extract_previous_verified_gallery(package, product_id=product_id) == v1_cdn


def test_repair_history_rejects_wrong_product_and_blocks_mixed_verification():
    product_id = 900101
    v1_cdn = [f"https://ir.ozone.ru/s3/multimedia/v1-{slot}.jpg" for slot in APPROVED_SLOT_IDS]
    wrong_product_receipt = _verified_receipt(product_id=999999, cdn_urls=v1_cdn, confirmed=True)
    package = _ui_requeued_package(
        product_id=product_id,
        repaired_slot="detail_03",
        prior_receipt=wrong_product_receipt,
        prior_upload_progress=wrong_product_receipt,
    )

    assert extract_previous_verified_gallery(package, product_id=product_id) is None

    verification = _run_mixed_readback_verification(
        package=package,
        product_id=product_id,
        v1_cdn=v1_cdn,
        repaired_slot="detail_03",
    )
    assert verification["confirmed"] is False
    assert verification["gallery_confirmed"] is False


def test_repair_history_rejects_uncertain_or_incomplete_previous_gallery():
    product_id = 900101
    v1_cdn = [f"https://ir.ozone.ru/s3/multimedia/v1-{slot}.jpg" for slot in APPROVED_SLOT_IDS]

    # Case 1: media_verification.confirmed is False (uncertain previous set)
    uncertain = _verified_receipt(
        product_id=product_id,
        cdn_urls=v1_cdn,
        confirmed=False,
        gallery_match_mode="uncertain_staged_cdn",
    )
    pkg_uncertain = _ui_requeued_package(
        product_id=product_id,
        prior_receipt=uncertain,
        prior_upload_progress=uncertain,
    )
    assert extract_previous_verified_gallery(pkg_uncertain, product_id=product_id) is None
    verification = _run_mixed_readback_verification(
        package=pkg_uncertain,
        product_id=product_id,
        v1_cdn=v1_cdn,
        repaired_slot="detail_03",
    )
    assert verification["confirmed"] is False
    assert verification["gallery_confirmed"] is False

    # Case 2: previous readback has only 7 images (not exact 8)
    incomplete = _verified_receipt(product_id=product_id, cdn_urls=v1_cdn[:7], confirmed=True)
    pkg_incomplete = _ui_requeued_package(
        product_id=product_id,
        prior_receipt=incomplete,
        prior_upload_progress=incomplete,
    )
    assert extract_previous_verified_gallery(pkg_incomplete, product_id=product_id) is None


def test_repair_history_does_not_fall_back_across_revision_gap_or_stale_revisions():
    product_id = 900101
    v1_cdn = [f"https://ir.ozone.ru/s3/multimedia/v1-{slot}.jpg" for slot in APPROVED_SLOT_IDS]
    rev1_receipt = _verified_receipt(product_id=product_id, cdn_urls=v1_cdn, confirmed=True)

    # Rev 1 confirmed -> Rev 2 repaired detail_01 but never uploaded -> Rev 3 repairs detail_03.
    # Rev 3 must NOT fall back to Rev 1 (nor to legacy upload_history), because Rev 1 is stale for detail_01.
    rev1_history = {
        "revision": 1,
        "previous_status": "completed",
        "result": rev1_receipt,
        "upload_progress": rev1_receipt,
        "slot_ids": ["detail_01"],
    }
    pkg_unverified_rev2 = _ui_requeued_package(
        product_id=product_id,
        repaired_slot="detail_03",
        prior_receipt=None,
        prior_upload_progress=None,
        prior_revision=2,
        next_revision=3,
        extra_history=[rev1_history],
    )
    pkg_unverified_rev2["upload_history"] = [{"upload_progress": deepcopy(rev1_receipt)}]
    assert extract_previous_verified_gallery(pkg_unverified_rev2, product_id=product_id) is None

    # Revision gap: history ends at revision 1 while current repair is revision 3.
    pkg_gap = _ui_requeued_package(
        product_id=product_id,
        repaired_slot="detail_03",
        prior_receipt=rev1_receipt,
        prior_upload_progress=rev1_receipt,
        prior_revision=1,
        next_revision=3,
    )
    assert extract_previous_verified_gallery(pkg_gap, product_id=product_id) is None

    # Mismatched repair_request.revision vs package.media_revision.
    pkg_mismatch = _ui_requeued_package(
        product_id=product_id,
        repaired_slot="detail_03",
        prior_receipt=rev1_receipt,
        prior_upload_progress=rev1_receipt,
        prior_revision=1,
        next_revision=2,
    )
    pkg_mismatch["media_revision"] = 3
    assert extract_previous_verified_gallery(pkg_mismatch, product_id=product_id) is None


def test_legacy_upload_history_still_works_without_repair_history():
    product_id = 900101
    v1_cdn = [f"https://ir.ozone.ru/s3/multimedia/v1-{slot}.jpg" for slot in APPROVED_SLOT_IDS]
    prior = _verified_receipt(product_id=product_id, cdn_urls=v1_cdn, confirmed=True)
    legacy_package = {
        "package_id": "ozon-image-legacy-001",
        "upload_history": [{"archived_at": "2026-11-29T01:00:00+00:00", "upload_progress": prior}],
    }

    assert extract_previous_verified_gallery(legacy_package, product_id=product_id) == v1_cdn
