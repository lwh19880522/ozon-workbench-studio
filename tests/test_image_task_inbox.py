from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys

import pytest

from ozon_v2.adapters.seller_api import SellerApiError
from ozon_v2.images.task_inbox import ImageTaskInbox, ImageTaskInboxError
from scripts.ozon_image_task_inbox import _resolve_product_id


def write_package(
    runtime_root: Path,
    package_id: str,
    *,
    run_id: str = "wb-oldest",
    created_at: str = "2026-08-01T00:00:00+00:00",
    batch_created_at: str | None = None,
) -> Path:
    path = runtime_root / "image_tasks" / "pending" / f"{package_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "kind": "ozon_product_image_generation_and_upload",
                "package_id": package_id,
                "status": "pending",
                "run_id": run_id,
                "seed_id": f"seed-{package_id}",
                "created_at": created_at,
                "batch_created_at": batch_created_at or created_at,
                "store_target": {
                    "seller_import_task_id": 7001,
                    "product_id": 900001,
                },
                "generation_contract": {
                    "generation_mode": "single_thread_8_grid",
                    "grid_layout": "4x2",
                    "public_media": "auto_quick_tunnel",
                    "identity_reference": {
                        "required": True,
                        "source": "generated_white_anchor",
                        "reference_index": 1,
                        "reference_count": 1,
                        "additional_image_references_allowed": False,
                        "reuse_for_all_finished_calls": True,
                        "reuse_for_repairs": True,
                        "product_identity_source": "white_anchor_only",
                        "composition_source": "fixed_skill_prompt_only",
                    }
                },
                "evidence": {},
            }
        ),
        encoding="utf-8",
    )
    return path


def grid_checkpoint(package_id: str) -> dict:
    return {
        "raw_grid_path": f"C:/generated/{package_id}/gallery-grid.png",
        "raw_grid_sha256": "a" * 64,
        "white_anchor_path": f"C:/generated/{package_id}/white-anchor.png",
        "white_anchor_sha256": "b" * 64,
    }


def generated_media(package_id: str) -> dict:
    return {
        "images": [
            {
                "slot_id": f"slot-{index}",
                "path": f"C:/generated/{package_id}/{index}.jpg",
            }
            for index in range(8)
        ],
        "video": f"C:/generated/{package_id}/slideshow.mp4",
        "video_cover": f"C:/generated/{package_id}/video_cover.jpg",
    }


def test_image_task_inbox_claims_oldest_package_and_moves_it_atomically(
    tmp_path: Path,
) -> None:
    write_package(tmp_path, "ozon-image-002")
    write_package(tmp_path, "ozon-image-001")
    inbox = ImageTaskInbox(tmp_path)

    claimed = inbox.claim_next()

    assert claimed is not None
    assert claimed["package_id"] == "ozon-image-001"
    assert claimed["status"] == "in_progress"
    assert claimed["assignment"]["executor"] == "ozon-product-media-generator"
    assert claimed["assignment"]["execution_mode"] == "single_thread"
    assert claimed["assignment"]["phase"] == "grid_generation"
    assert not (tmp_path / "image_tasks" / "pending" / "ozon-image-001.json").exists()
    assert (tmp_path / "image_tasks" / "in_progress" / "ozon-image-001.json").is_file()


def test_image_task_inbox_rejects_ozon_reference_images_before_claim(
    tmp_path: Path,
) -> None:
    package = write_package(tmp_path, "ozon-image-001")
    payload = json.loads(package.read_text(encoding="utf-8"))
    payload["evidence"]["ozon_reference_images"] = ["https://example.test/ozon.jpg"]
    package.write_text(json.dumps(payload), encoding="utf-8")
    inbox = ImageTaskInbox(tmp_path)

    with pytest.raises(
        ImageTaskInboxError,
        match="must not send Ozon images to generation",
    ):
        inbox.claim_next()

    assert package.is_file()
    assert not (
        tmp_path / "image_tasks" / "in_progress" / "ozon-image-001.json"
    ).exists()


def test_image_task_inbox_completion_is_owned_and_never_returns_to_workbench(
    tmp_path: Path,
) -> None:
    write_package(tmp_path, "ozon-image-001")
    inbox = ImageTaskInbox(tmp_path)
    generated = inbox.claim_next()
    inbox.stage_grid(generated["package_id"], grid_checkpoint(generated["package_id"]))
    cropped = inbox.claim_next()
    assert cropped["assignment"]["phase"] == "grid_crop"
    inbox.stage_media(cropped["package_id"], generated_media(cropped["package_id"]))
    upload = inbox.claim_next()
    assert upload["assignment"]["phase"] == "upload_only"

    completed = inbox.complete(
        "ozon-image-001",
        {"ozon_picture_import": "accepted"},
    )

    assert completed["status"] == "completed"
    assert completed["result"]["ozon_picture_import"] == "accepted"
    assert (tmp_path / "image_tasks" / "completed" / "ozon-image-001.json").is_file()
    assert inbox.status()["counts"] == {
        "pending": 0,
        "in_progress": 0,
        "grid_ready": 0,
        "awaiting_product": 0,
        "completed": 1,
        "failed": 0,
    }


def test_image_task_inbox_can_release_package_when_auto_gateway_cannot_start(
    tmp_path: Path,
) -> None:
    write_package(tmp_path, "ozon-image-001")
    inbox = ImageTaskInbox(tmp_path)
    inbox.claim_next()

    released = inbox.release(
        "ozon-image-001",
        "automatic_public_gateway_unavailable",
    )

    assert released["status"] == "pending"
    assert released["last_release"]["reason"] == "automatic_public_gateway_unavailable"
    assert "assignment" not in released
    assert (tmp_path / "image_tasks" / "pending" / "ozon-image-001.json").is_file()
    assert not (
        tmp_path / "image_tasks" / "in_progress" / "ozon-image-001.json"
    ).exists()


def test_image_task_inbox_never_claims_a_second_active_package(
    tmp_path: Path,
) -> None:
    write_package(tmp_path, "ozon-image-001")
    inbox = ImageTaskInbox(tmp_path)
    first = inbox.claim_next()
    write_package(tmp_path, "ozon-image-002")

    second = inbox.claim_next()

    assert first is not None
    assert second is None
    assert (tmp_path / "image_tasks" / "pending" / "ozon-image-002.json").is_file()


def test_image_task_inbox_finishes_each_product_media_before_generating_next_grid(
    tmp_path: Path,
) -> None:
    write_package(tmp_path, "ozon-image-002")
    write_package(tmp_path, "ozon-image-001")
    inbox = ImageTaskInbox(tmp_path)

    first = inbox.claim_next()
    assert first["assignment"]["phase"] == "grid_generation"
    inbox.stage_grid(first["package_id"], grid_checkpoint(first["package_id"]))

    first_crop = inbox.claim_next()
    assert first_crop["package_id"] == "ozon-image-001"
    assert first_crop["assignment"]["phase"] == "grid_crop"
    inbox.stage_media(
        first_crop["package_id"],
        generated_media(first_crop["package_id"]),
    )

    second = inbox.claim_next()
    assert second["package_id"] == "ozon-image-002"
    assert second["assignment"]["phase"] == "grid_generation"


def test_image_task_inbox_uploads_only_after_every_product_media_is_ready(
    tmp_path: Path,
) -> None:
    write_package(tmp_path, "ozon-image-002")
    write_package(tmp_path, "ozon-image-001")
    inbox = ImageTaskInbox(tmp_path)

    first = inbox.claim_next()
    inbox.stage_grid(first["package_id"], grid_checkpoint(first["package_id"]))
    first_crop = inbox.claim_next()
    inbox.stage_media(
        first_crop["package_id"],
        generated_media(first_crop["package_id"]),
    )

    second = inbox.claim_next()
    assert second["package_id"] == "ozon-image-002"
    assert second["assignment"]["phase"] == "grid_generation"
    inbox.stage_grid(second["package_id"], grid_checkpoint(second["package_id"]))
    second_crop = inbox.claim_next()
    inbox.stage_media(
        second_crop["package_id"],
        generated_media(second_crop["package_id"]),
    )

    first_upload = inbox.claim_next()
    assert first_upload["package_id"] == "ozon-image-001"
    assert first_upload["assignment"]["phase"] == "upload_only"
    inbox.complete(first_upload["package_id"], {"ozon_picture_import": "accepted"})
    second_upload = inbox.claim_next()
    assert second_upload["package_id"] == "ozon-image-002"
    assert second_upload["assignment"]["phase"] == "upload_only"


def test_image_task_inbox_releases_crop_back_to_grid_ready(
    tmp_path: Path,
) -> None:
    write_package(tmp_path, "ozon-image-001")
    inbox = ImageTaskInbox(tmp_path)
    generated = inbox.claim_next()
    inbox.stage_grid(generated["package_id"], grid_checkpoint(generated["package_id"]))
    cropped = inbox.claim_next()

    released = inbox.release(cropped["package_id"], "crop_validation_retry")

    assert released["status"] == "grid_ready"
    assert (tmp_path / "image_tasks" / "grid_ready" / "ozon-image-001.json").is_file()


def test_image_task_inbox_finishes_the_oldest_batch_before_the_next_batch(
    tmp_path: Path,
) -> None:
    write_package(
        tmp_path,
        "ozon-image-001",
        run_id="wb-new",
        created_at="2026-08-01T02:00:00+00:00",
    )
    write_package(
        tmp_path,
        "ozon-image-003",
        run_id="wb-old",
        created_at="2026-08-01T01:00:00+00:00",
    )
    write_package(
        tmp_path,
        "ozon-image-002",
        run_id="wb-old",
        created_at="2026-08-01T01:01:00+00:00",
    )
    inbox = ImageTaskInbox(tmp_path)

    first = inbox.claim_next()
    inbox.stage_grid(first["package_id"], grid_checkpoint(first["package_id"]))
    first_crop = inbox.claim_next()
    inbox.stage_media(
        first_crop["package_id"],
        generated_media(first_crop["package_id"]),
    )
    second = inbox.claim_next()
    inbox.stage_grid(second["package_id"], grid_checkpoint(second["package_id"]))
    second_crop = inbox.claim_next()
    inbox.stage_media(
        second_crop["package_id"],
        generated_media(second_crop["package_id"]),
    )
    first_upload = inbox.claim_next()

    assert first["run_id"] == "wb-old"
    assert second["run_id"] == "wb-old"
    assert first_crop["run_id"] == "wb-old"
    assert first_crop["assignment"]["phase"] == "grid_crop"
    assert second_crop["run_id"] == "wb-old"
    assert second_crop["assignment"]["phase"] == "grid_crop"
    assert first_upload["run_id"] == "wb-old"
    assert first_upload["assignment"]["phase"] == "upload_only"
    assert (tmp_path / "image_tasks" / "pending" / "ozon-image-001.json").is_file()


def test_image_task_inbox_uses_batch_creation_time_when_old_package_is_rebuilt(
    tmp_path: Path,
) -> None:
    write_package(
        tmp_path,
        "ozon-image-new",
        run_id="wb-new",
        created_at="2026-08-01T02:01:00+00:00",
        batch_created_at="2026-08-01T02:00:00+00:00",
    )
    write_package(
        tmp_path,
        "ozon-image-old-rebuilt",
        run_id="wb-old",
        created_at="2026-08-01T03:00:00+00:00",
        batch_created_at="2026-08-01T01:00:00+00:00",
    )
    inbox = ImageTaskInbox(tmp_path)

    claimed = inbox.claim_next()

    assert claimed["run_id"] == "wb-old"
    assert claimed["assignment"]["phase"] == "grid_generation"


def test_image_task_inbox_rejects_package_without_exact_ozon_product_binding(
    tmp_path: Path,
) -> None:
    package = write_package(tmp_path, "ozon-image-001")
    payload = json.loads(package.read_text(encoding="utf-8"))
    payload["store_target"]["product_id"] = None
    package.write_text(json.dumps(payload), encoding="utf-8")
    inbox = ImageTaskInbox(tmp_path)

    with pytest.raises(
        ImageTaskInboxError,
        match="positive product_id",
    ):
        inbox.claim_next()

    assert package.is_file()


def test_schema3_deferred_package_can_generate_then_wait_for_product_binding(
    tmp_path: Path,
) -> None:
    package = write_package(tmp_path, "ozon-image-deferred")
    payload = json.loads(package.read_text(encoding="utf-8"))
    payload["schema_version"] = 3
    payload["store_target"].update(
        {
            "product_id": None,
            "binding_state": "awaiting_ozon_product",
        }
    )
    package.write_text(json.dumps(payload), encoding="utf-8")
    inbox = ImageTaskInbox(tmp_path)

    generated = inbox.claim_next()
    inbox.stage_grid(
        generated["package_id"],
        grid_checkpoint(generated["package_id"]),
    )
    claimed = inbox.claim_next()
    assert claimed["assignment"]["phase"] == "grid_crop"
    inbox.stage_media(
        claimed["package_id"],
        generated_media(claimed["package_id"]),
    )
    claimed = inbox.claim_next()
    assert claimed["assignment"]["phase"] == "upload_only"
    waiting = inbox.await_product(
        claimed["package_id"],
        generated_media(claimed["package_id"]),
    )

    assert waiting["status"] == "awaiting_product"
    assert waiting["store_target"]["binding_state"] == "awaiting_ozon_product"
    assert len(waiting["generated_media"]["images"]) == 8
    assert (
        tmp_path
        / "image_tasks"
        / "awaiting_product"
        / "ozon-image-deferred.json"
    ).is_file()


def test_deferred_upload_does_not_bind_uncreated_ozon_internal_product_id() -> None:
    class FailedSellerApi:
        def get_product_state_by_offer_id(self, offer_id: str) -> dict:
            return {
                "offer_id": offer_id,
                "product_id": 7002,
                "sku": 0,
                "is_created": False,
                "validation_status": "pending",
            }

        def get_product_import_info(self, task_id: int) -> dict:
            return {
                "task_id": task_id,
                "items": [
                    {
                        "offer_id": "OZV2-FAILED",
                        "product_id": 7002,
                        "sku": 0,
                        "is_created": False,
                        "status": "failed",
                    }
                ],
            }

    package = {
        "store_target": {
            "seller_import_task_id": 7001,
            "offer_id": "OZV2-FAILED",
            "product_id": None,
            "binding_state": "awaiting_ozon_product",
        }
    }

    with pytest.raises(SellerApiError, match="not ready"):
        _resolve_product_id(package, FailedSellerApi())


_SLOTS = (
    "main_01",
    "main_02",
    "detail_01",
    "detail_02",
    "detail_03",
    "detail_04",
    "detail_05",
    "detail_06",
)


def _sample_manifest(package_id: str, *, slot_digests: dict[str, str] | None = None) -> dict:
    digests = slot_digests or {slot: f"{idx + 1:x}" * 64 for idx, slot in enumerate(_SLOTS)}
    return {
        "schema_version": 1,
        "media_revision_sha256": "9" * 64,
        "slot_order": list(_SLOTS),
        "images": [
            {
                "slot_id": slot,
                "path": f"C:/generated/{package_id}/{slot}.jpg",
                "sha256": digests[slot],
                "decoded_sha256": digests[slot],
                "width": 750,
                "height": 1000,
            }
            for slot in _SLOTS
        ],
        "video": {
            "path": f"C:/generated/{package_id}/slideshow.mp4",
            "sha256": "d" * 64,
        },
        "video_cover": {
            "path": f"C:/generated/{package_id}/video_cover.jpg",
            "sha256": "e" * 64,
        },
        "grid_checkpoint": {
            "raw_grid_sha256": "a" * 64,
            "white_anchor_sha256": "b" * 64,
        },
        "repair": None,
    }


def _approved_slot_media(
    package_id: str,
    *,
    slot_digests: dict[str, str] | None = None,
    include_manifest: bool = True,
) -> dict:
    digests = slot_digests or {slot: f"{idx + 1:x}" * 64 for idx, slot in enumerate(_SLOTS)}
    media: dict = {
        "images": [
            {
                "slot_id": slot,
                "path": f"C:/generated/{package_id}/{slot}.jpg",
                "sha256": digests[slot],
            }
            for slot in _SLOTS
        ],
        "video": f"C:/generated/{package_id}/slideshow.mp4",
        "video_cover": f"C:/generated/{package_id}/video_cover.jpg",
    }
    if include_manifest:
        media["manifest"] = _sample_manifest(package_id, slot_digests=digests)
    return media


def test_claim_next_run_scoped_filters_before_unrelated_validation(
    tmp_path: Path,
) -> None:
    broken = write_package(
        tmp_path,
        "ozon-image-broken",
        run_id="wb-broken",
        created_at="2026-08-01T00:00:00+00:00",
    )
    broken_payload = json.loads(broken.read_text(encoding="utf-8"))
    broken_payload["evidence"]["ozon_reference_images"] = ["https://example.test/ozon.jpg"]
    broken.write_text(json.dumps(broken_payload), encoding="utf-8")

    corrupt = tmp_path / "image_tasks" / "pending" / "ozon-image-corrupt.json"
    corrupt.write_text("{not valid json", encoding="utf-8")

    write_package(
        tmp_path,
        "ozon-image-target",
        run_id="wb-target",
        created_at="2026-08-01T02:00:00+00:00",
    )
    inbox = ImageTaskInbox(tmp_path)

    claimed = inbox.claim_next(run_id="wb-target")

    assert claimed is not None
    assert claimed["package_id"] == "ozon-image-target"
    assert claimed["run_id"] == "wb-target"
    assert claimed["assignment"]["phase"] == "grid_generation"

    inbox.release("ozon-image-target", "release_for_validation_check")
    with pytest.raises(ImageTaskInboxError, match="must not send Ozon images"):
        inbox.claim_next(run_id="wb-broken")
    with pytest.raises(ImageTaskInboxError, match="non-empty"):
        inbox.claim_next(run_id="   ")


def test_claim_next_run_scoped_enforces_global_single_active_worker(
    tmp_path: Path,
) -> None:
    write_package(tmp_path, "ozon-image-a", run_id="wb-a")
    write_package(tmp_path, "ozon-image-b", run_id="wb-b")
    inbox = ImageTaskInbox(tmp_path)

    active = inbox.claim_next(run_id="wb-a")
    assert active is not None
    assert inbox.claim_next(run_id="wb-b") is None

    inbox.release("ozon-image-a", "done_testing")
    second = inbox.claim_next(run_id="wb-b")
    assert second is not None
    assert second["package_id"] == "ozon-image-b"


def test_batch_upload_barrier_blocks_on_local_failure_and_allows_other_eligible_work(
    tmp_path: Path,
) -> None:
    write_package(
        tmp_path,
        "ozon-image-p1",
        run_id="wb-old",
        created_at="2026-08-01T01:00:00+00:00",
    )
    write_package(
        tmp_path,
        "ozon-image-p2",
        run_id="wb-old",
        created_at="2026-08-01T01:01:00+00:00",
    )
    write_package(
        tmp_path,
        "ozon-image-p3",
        run_id="wb-old",
        created_at="2026-08-01T01:02:00+00:00",
    )
    write_package(
        tmp_path,
        "ozon-image-q1",
        run_id="wb-new",
        created_at="2026-08-01T02:00:00+00:00",
    )
    inbox = ImageTaskInbox(tmp_path)

    # p1 reaches upload_only
    p1 = inbox.claim_next()
    assert p1["package_id"] == "ozon-image-p1"
    inbox.stage_grid(p1["package_id"], grid_checkpoint(p1["package_id"]))
    p1_crop = inbox.claim_next()
    inbox.stage_media(p1_crop["package_id"], generated_media(p1_crop["package_id"]))

    # p2 fails locally during grid_generation
    p2 = inbox.claim_next()
    assert p2["package_id"] == "ozon-image-p2"
    inbox.fail(p2["package_id"], "local_grid_generation_error")

    # p3 in the same batch is still eligible for generation/crop
    p3 = inbox.claim_next()
    assert p3["package_id"] == "ozon-image-p3"
    assert p3["assignment"]["phase"] == "grid_generation"
    inbox.stage_grid(p3["package_id"], grid_checkpoint(p3["package_id"]))
    p3_crop = inbox.claim_next()
    assert p3_crop["package_id"] == "ozon-image-p3"
    assert p3_crop["assignment"]["phase"] == "grid_crop"
    inbox.stage_media(p3_crop["package_id"], generated_media(p3_crop["package_id"]))

    # wb-old now only has upload_only candidates, blocked by failed p2
    assert inbox.claim_next(run_id="wb-old") is None

    # Unscoped claim_next skips blocked wb-old upload and runs eligible wb-new work
    q1 = inbox.claim_next()
    assert q1 is not None
    assert q1["run_id"] == "wb-new"
    assert q1["package_id"] == "ozon-image-q1"
    inbox.release(q1["package_id"], "yield_to_old_batch")

    # Resuming p2 and finishing its media clears the barrier for wb-old
    inbox.resume_failed("ozon-image-p2", "operator authorized retry")
    p2_retry = inbox.claim_next(run_id="wb-old")
    assert p2_retry["package_id"] == "ozon-image-p2"
    assert p2_retry["assignment"]["phase"] == "grid_generation"
    inbox.stage_grid(p2_retry["package_id"], grid_checkpoint(p2_retry["package_id"]))
    p2_crop = inbox.claim_next(run_id="wb-old")
    assert p2_crop["assignment"]["phase"] == "grid_crop"
    inbox.stage_media(p2_crop["package_id"], generated_media(p2_crop["package_id"]))

    upload = inbox.claim_next(run_id="wb-old")
    assert upload is not None
    assert upload["package_id"] == "ozon-image-p1"
    assert upload["assignment"]["phase"] == "upload_only"


def test_batch_upload_barrier_blocks_grid_crop_failure_but_allows_sibling_after_upload_failure(
    tmp_path: Path,
) -> None:
    write_package(tmp_path, "ozon-image-p1", run_id="wb-1", created_at="2026-08-01T01:00:00+00:00")
    write_package(tmp_path, "ozon-image-p2", run_id="wb-1", created_at="2026-08-01T01:01:00+00:00")
    inbox = ImageTaskInbox(tmp_path)

    p1 = inbox.claim_next()
    inbox.stage_grid(p1["package_id"], grid_checkpoint(p1["package_id"]))
    inbox.claim_next()
    inbox.stage_media("ozon-image-p1", generated_media("ozon-image-p1"))

    p2 = inbox.claim_next()
    inbox.stage_grid(p2["package_id"], grid_checkpoint(p2["package_id"]))
    p2_crop = inbox.claim_next()
    assert p2_crop["assignment"]["phase"] == "grid_crop"
    inbox.fail("ozon-image-p2", "crop_failed")

    assert inbox.claim_next(run_id="wb-1") is None

    inbox.resume_failed("ozon-image-p2", "retry crop")
    p2_crop_retry = inbox.claim_next(run_id="wb-1")
    assert p2_crop_retry["assignment"]["phase"] == "grid_crop"
    inbox.stage_media("ozon-image-p2", generated_media("ozon-image-p2"))

    # Both are media-ready; failing p1 during upload_only must not block p2 upload_only
    p1_upload = inbox.claim_next(run_id="wb-1")
    assert p1_upload["package_id"] == "ozon-image-p1"
    assert p1_upload["assignment"]["phase"] == "upload_only"
    inbox.fail("ozon-image-p1", "seller_api_error")

    p2_upload = inbox.claim_next(run_id="wb-1")
    assert p2_upload is not None
    assert p2_upload["package_id"] == "ozon-image-p2"
    assert p2_upload["assignment"]["phase"] == "upload_only"


def test_stale_claim_lock_file_does_not_strand_queue(tmp_path: Path) -> None:
    write_package(tmp_path, "ozon-image-001")
    lock_path = tmp_path / "image_tasks" / ".claim.lock"
    lock_path.write_text(json.dumps({"pid": 999999, "stale": True}), encoding="utf-8")
    inbox = ImageTaskInbox(tmp_path)

    with inbox.claim_lock() as acquired:
        assert acquired is True
        with inbox._acquire_claim_lock() as nested:
            assert nested is False
        assert inbox.claim_next() is None

    claimed = inbox.claim_next()

    assert claimed is not None
    assert claimed["package_id"] == "ozon-image-001"
    assert not lock_path.exists()


def test_live_and_crashed_process_os_claim_lock(tmp_path: Path) -> None:
    write_package(tmp_path, "ozon-image-001")
    inbox = ImageTaskInbox(tmp_path)
    lock_path = tmp_path / "image_tasks" / ".claim.lock"

    holder_script = (
        "import os, sys, time\n"
        "path = sys.argv[1]\n"
        "fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)\n"
        "if os.name == 'nt':\n"
        "    import msvcrt\n"
        "    os.lseek(fd, 0, os.SEEK_SET)\n"
        "    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)\n"
        "else:\n"
        "    import fcntl\n"
        "    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "os.lseek(fd, 0, os.SEEK_SET)\n"
        "os.ftruncate(fd, 0)\n"
        "os.write(fd, str(os.getpid()).encode('ascii'))\n"
        "print('LOCKED', flush=True)\n"
        "time.sleep(30)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", holder_script, str(lock_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        assert proc.stdout.readline().strip() == "LOCKED"
        # Live process holds OS lock -> claim_next must return None without hanging
        assert inbox.claim_next() is None
        assert (tmp_path / "image_tasks" / "pending" / "ozon-image-001.json").is_file()
    finally:
        proc.kill()
        proc.wait(timeout=5)

    # Lock file remains on disk after abrupt crash, but OS released the lock
    assert lock_path.exists()
    claimed = inbox.claim_next()
    assert claimed is not None
    assert claimed["package_id"] == "ozon-image-001"


def test_concurrent_threads_and_subprocesses_enforce_single_claim(
    tmp_path: Path,
) -> None:
    write_package(tmp_path, "ozon-image-001")
    write_package(tmp_path, "ozon-image-002")
    inbox = ImageTaskInbox(tmp_path)

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: inbox.claim_next(), range(6)))

    claimed = [item for item in results if item is not None]
    assert len(claimed) == 1
    assert len(list((tmp_path / "image_tasks" / "in_progress").glob("*.json"))) == 1

    # Also verify cross-process race on a fresh runtime root
    proc_root = tmp_path / "multiproc"
    write_package(proc_root, "ozon-image-p1")
    write_package(proc_root, "ozon-image-p2")
    worker_code = (
        "import json, sys\n"
        "from ozon_v2.images.task_inbox import ImageTaskInbox\n"
        "res = ImageTaskInbox(sys.argv[1]).claim_next()\n"
        "print(json.dumps(res['package_id'] if res else None))\n"
    )
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", worker_code, str(proc_root)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(4)
    ]
    outputs = []
    for proc in procs:
        stdout, stderr = proc.communicate(timeout=15)
        assert proc.returncode == 0, stderr
        outputs.append(json.loads(stdout.strip()))
    assert len([pkg for pkg in outputs if pkg is not None]) == 1
    assert len(list((proc_root / "image_tasks" / "in_progress").glob("*.json"))) == 1


def test_stage_media_validates_and_persists_manifest_and_await_product_retains_it(
    tmp_path: Path,
) -> None:
    package_path = write_package(tmp_path, "ozon-image-manifest")
    payload = json.loads(package_path.read_text(encoding="utf-8"))
    payload["schema_version"] = 3
    payload["store_target"].update({"product_id": None, "binding_state": "awaiting_ozon_product"})
    package_path.write_text(json.dumps(payload), encoding="utf-8")

    inbox = ImageTaskInbox(tmp_path)
    inbox.claim_next()
    inbox.stage_grid("ozon-image-manifest", grid_checkpoint("ozon-image-manifest"))
    inbox.claim_next()

    # Invalid manifests are rejected before leaving in_progress
    for bad_manifest in ({}, "", "relative/manifest.json", 123, {"media_revision_sha256": "bad"}):
        bad_media = {**generated_media("ozon-image-manifest"), "manifest": bad_manifest}
        with pytest.raises(ImageTaskInboxError, match="manifest"):
            inbox.stage_media("ozon-image-manifest", bad_media)
    assert (tmp_path / "image_tasks" / "in_progress" / "ozon-image-manifest.json").is_file()

    # Valid CLI manifest dict is stored and persisted on disk
    media = _approved_slot_media("ozon-image-manifest", include_manifest=True)
    staged = inbox.stage_media("ozon-image-manifest", media)
    assert staged["generated_media"]["manifest"] == media["manifest"]

    persisted = json.loads(
        (tmp_path / "image_tasks" / "pending" / "ozon-image-manifest.json").read_text(encoding="utf-8")
    )
    assert persisted["generated_media"]["manifest"] == media["manifest"]

    # Deferred await_product retains staged manifest even if caller omits it
    upload = inbox.claim_next()
    assert upload["assignment"]["phase"] == "upload_only"
    assert upload["generated_media"]["manifest"] == media["manifest"]
    waiting = inbox.await_product(
        "ozon-image-manifest",
        {
            "images": media["images"],
            "video": media["video"],
            "video_cover": media["video_cover"],
        },
    )
    assert waiting["generated_media"]["manifest"] == media["manifest"]


def test_repair_request_grid_ready_enforces_frozen_slots_and_preserves_ids(
    tmp_path: Path,
) -> None:
    original_digests = {slot: f"{idx + 1:x}" * 64 for idx, slot in enumerate(_SLOTS)}
    frozen = {slot: digest for slot, digest in original_digests.items() if slot != "detail_02"}

    # Build a repair package directly in grid_ready without approval signal
    pending_path = write_package(tmp_path, "ozon-image-repair")
    payload = json.loads(pending_path.read_text(encoding="utf-8"))
    pending_path.unlink()
    payload["status"] = "grid_ready"
    payload["media_revision"] = 2
    payload["grid_checkpoint"] = grid_checkpoint("ozon-image-repair")
    payload["local_ui_metadata"] = {"note": "keep-me"}
    payload["repair_request"] = {
        "repair_id": "repair-keep-id-001",
        "slot_ids": ["detail_02"],
        "frozen_sha256": frozen,
        "revision": 2,
    }
    grid_ready_path = tmp_path / "image_tasks" / "grid_ready" / "ozon-image-repair.json"
    grid_ready_path.parent.mkdir(parents=True, exist_ok=True)

    # Non-canonical repair shapes (non-dict frozen_sha256 or overlapping slot_ids) are rejected
    for bad_repair in (
        {"slot_ids": ["detail_02"], "frozen_sha256": "a" * 64},
        {"slot_ids": ["detail_02"], "frozen_sha256": {**frozen, "detail_02": "a" * 64}},
    ):
        grid_ready_path.write_text(json.dumps({**payload, "repair_request": bad_repair}), encoding="utf-8")
        with pytest.raises(ImageTaskInboxError, match="repair_request"):
            ImageTaskInbox(tmp_path).claim_next()

    grid_ready_path.write_text(json.dumps(payload), encoding="utf-8")

    inbox = ImageTaskInbox(tmp_path)
    claimed = inbox.claim_next()
    assert claimed is not None
    assert claimed["assignment"]["phase"] == "grid_crop"
    assert claimed["package_id"] == "ozon-image-repair"
    assert claimed["repair_request"]["repair_id"] == "repair-keep-id-001"
    assert claimed["local_ui_metadata"] == {"note": "keep-me"}

    # Tampering with a frozen slot digest must fail staging
    tampered_digests = {**original_digests, "detail_02": "f" * 64, "main_01": "0" * 64}
    with pytest.raises(ImageTaskInboxError, match="Frozen slot main_01"):
        inbox.stage_media(
            "ozon-image-repair",
            _approved_slot_media("ozon-image-repair", slot_digests=tampered_digests),
        )

    # Valid repair keeps all frozen digests intact and updates only detail_02
    repaired_digests = {**original_digests, "detail_02": "f" * 64}
    repaired_media = _approved_slot_media("ozon-image-repair", slot_digests=repaired_digests)
    staged = inbox.stage_media("ozon-image-repair", repaired_media)
    assert staged["package_id"] == "ozon-image-repair"
    assert staged["store_target"]["product_id"] == 900001
    assert staged["store_target"]["seller_import_task_id"] == 7001
    assert staged["repair_request"]["repair_id"] == "repair-keep-id-001"
    assert staged["local_ui_metadata"] == {"note": "keep-me"}
    assert staged["generated_media"]["manifest"] == repaired_media["manifest"]

    # Without conditional approval signal, upload_only is immediately claimable
    upload = inbox.claim_next()
    assert upload is not None
    assert upload["assignment"]["phase"] == "upload_only"
    assert upload["repair_request"]["repair_id"] == "repair-keep-id-001"


def test_repair_request_conditional_approval_gates_upload_until_explicitly_approved(
    tmp_path: Path,
) -> None:
    digests = {slot: f"{idx + 1:x}" * 64 for idx, slot in enumerate(_SLOTS)}
    frozen = {slot: digest for slot, digest in digests.items() if slot != "detail_03"}

    pending_path = write_package(
        tmp_path,
        "ozon-image-repair-gated",
        run_id="wb-repair",
        created_at="2026-08-01T01:00:00+00:00",
    )
    payload = json.loads(pending_path.read_text(encoding="utf-8"))
    pending_path.unlink()
    payload["status"] = "grid_ready"
    payload["media_revision"] = 2
    payload["grid_checkpoint"] = grid_checkpoint("ozon-image-repair-gated")
    payload["repair_request"] = {
        "repair_id": "repair-gated-42",
        "slot_ids": ["detail_03"],
        "frozen_sha256": frozen,
        "feedback": [
            {"slot_id": "detail_03", "issue_code": "composition", "note": "fix framing"}
        ],
        "require_explicit_approval": True,
        "revision": 2,
    }
    grid_ready_path = tmp_path / "image_tasks" / "grid_ready" / "ozon-image-repair-gated.json"
    grid_ready_path.parent.mkdir(parents=True, exist_ok=True)
    grid_ready_path.write_text(json.dumps(payload), encoding="utf-8")

    # Add an unrelated eligible batch to confirm unblocked work still progresses
    write_package(
        tmp_path,
        "ozon-image-other",
        run_id="wb-other",
        created_at="2026-08-01T02:00:00+00:00",
    )

    inbox = ImageTaskInbox(tmp_path)
    claimed = inbox.claim_next(run_id="wb-repair")
    assert claimed is not None
    assert claimed["assignment"]["phase"] == "grid_crop"

    repaired_digests = {**digests, "detail_03": "e" * 64}
    staged = inbox.stage_media(
        "ozon-image-repair-gated",
        _approved_slot_media("ozon-image-repair-gated", slot_digests=repaired_digests),
    )
    assert staged["repaired_media_approval"]["required"] is True
    assert staged["repaired_media_approval"]["approved"] is False
    assert staged["repaired_media_approval"]["status"] == "awaiting_approval"

    # Must not upload before explicit approval
    assert inbox.claim_next(run_id="wb-repair") is None

    # Unscoped claim_next allows other eligible work while repair awaits approval
    other = inbox.claim_next()
    assert other is not None
    assert other["run_id"] == "wb-other"
    inbox.release(other["package_id"], "done_checking_other_work")

    # Stale media_revision, missing slot_sha256, or mismatched slot_sha256 must not unlock upload
    staged_file = tmp_path / "image_tasks" / "pending" / "ozon-image-repair-gated.json"
    on_disk = json.loads(staged_file.read_text(encoding="utf-8"))
    for bad_review in (
        {
            "status": "approved",
            "media_revision": 1,
            "slot_sha256": repaired_digests,
            "approved_at": "2099-01-01T00:00:00+00:00",
        },
        {
            "status": "approved",
            "media_revision": 2,
            "approved_at": "2099-01-01T00:00:00+00:00",
        },
        {
            "status": "approved",
            "media_revision": 2,
            "slot_sha256": {**repaired_digests, "detail_03": "0" * 64},
            "approved_at": "2099-01-01T00:00:00+00:00",
        },
    ):
        on_disk["review_approval"] = bad_review
        staged_file.write_text(json.dumps(on_disk), encoding="utf-8")
        assert inbox.claim_next(run_id="wb-repair") is None

    # Matching revision and slot_sha256 review_approval unlocks upload while preserving IDs
    on_disk["review_approval"] = {
        "status": "approved",
        "media_revision": 2,
        "slot_sha256": repaired_digests,
        "approved_at": "2099-01-01T00:00:00+00:00",
    }
    staged_file.write_text(json.dumps(on_disk), encoding="utf-8")
    upload = inbox.claim_next(run_id="wb-repair")
    assert upload is not None
    assert upload["assignment"]["phase"] == "upload_only"
    assert upload["package_id"] == "ozon-image-repair-gated"
    assert upload["repair_request"]["repair_id"] == "repair-gated-42"

    # Re-staging a new revision invalidates prior review_approval and repaired_media_approval
    inbox.release("ozon-image-repair-gated", "reopen_for_rev3")
    pending_reopened = json.loads(staged_file.read_text(encoding="utf-8"))
    staged_file.unlink()
    pending_reopened["status"] = "grid_ready"
    pending_reopened.pop("resume_mode", None)
    pending_reopened["media_revision"] = 3
    grid_ready_path.write_text(json.dumps(pending_reopened), encoding="utf-8")

    rev3_crop = inbox.claim_next(run_id="wb-repair")
    assert rev3_crop is not None
    assert rev3_crop["assignment"]["phase"] == "grid_crop"
    rev3_digests = {**digests, "detail_03": "f" * 64}
    rev3_staged = inbox.stage_media(
        "ozon-image-repair-gated",
        _approved_slot_media("ozon-image-repair-gated", slot_digests=rev3_digests),
    )
    assert "review_approval" not in rev3_staged
    assert rev3_staged["repaired_media_approval"]["approved"] is False
    assert rev3_staged["repaired_media_approval"]["status"] == "awaiting_approval"
    assert rev3_staged["repaired_media_approval"]["media_revision"] == 3
    assert inbox.claim_next(run_id="wb-repair") is None


def test_repair_request_all_eight_slots_empty_frozen_map_and_approve_method(
    tmp_path: Path,
) -> None:
    pending_path = write_package(tmp_path, "ozon-image-full-repair", run_id="wb-full")
    payload = json.loads(pending_path.read_text(encoding="utf-8"))
    pending_path.unlink()
    payload["status"] = "grid_ready"
    payload["media_revision"] = 2
    payload["repair_request"] = {
        "repair_id": "repair-all-8",
        "slot_ids": list(_SLOTS),
        "frozen_sha256": {},
        "require_explicit_approval": True,
    }
    grid_ready_path = tmp_path / "image_tasks" / "grid_ready" / "ozon-image-full-repair.json"
    grid_ready_path.parent.mkdir(parents=True, exist_ok=True)
    grid_ready_path.write_text(json.dumps(payload), encoding="utf-8")

    inbox = ImageTaskInbox(tmp_path)
    claimed = inbox.claim_next(run_id="wb-full")
    assert claimed is not None
    assert claimed["assignment"]["phase"] == "grid_crop"

    inbox.stage_media("ozon-image-full-repair", _approved_slot_media("ozon-image-full-repair"))
    assert inbox.claim_next(run_id="wb-full") is None

    approved = inbox.approve_repaired_media(
        "ozon-image-full-repair",
        approved_by="operator",
        note="verified repaired images",
    )
    assert approved["repaired_media_approval"]["approved"] is True
    assert approved["repaired_media_approval"]["status"] == "approved"
    assert approved["repaired_media_approval"]["approved_at"]
    assert approved["repaired_media_approval"]["media_revision"] == 2
    assert len(approved["repaired_media_approval"]["slot_sha256"]) == 8
    assert approved["repair_request"]["repair_id"] == "repair-all-8"

    upload = inbox.claim_next(run_id="wb-full")
    assert upload is not None
    assert upload["assignment"]["phase"] == "upload_only"
    assert upload["package_id"] == "ozon-image-full-repair"
