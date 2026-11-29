"""Validated, scoped review, approval, and slot-repair operations for JSON image task packages."""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import time
from typing import Any, Iterator
from urllib.parse import quote

from ozon_v2.adapters.fs_repo import FsRepo
from ozon_v2.images.queue import MAX_REVIEW_NOTE_LENGTH, REPAIR_ISSUE_CODES
from ozon_v2.images.task_inbox import ImageTaskInbox
from ozon_v2.images.visual_design import SCENE_SLOTS
from ozon_v2.workbench.media_proof import (
    _IMAGE_TYPES,
    _SAFE_ID,
    _observed_digest,
    _same_identity,
    _scoped_image,
)

LIFECYCLE_DIRS = (
    "pending",
    "in_progress",
    "grid_ready",
    "awaiting_product",
    "completed",
    "failed",
)
_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")


class PackageReviewError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class BoundPackage:
    run_id: str
    seed_id: str
    package_id: str
    path: Path
    lifecycle_dir: str
    payload: dict[str, Any]
    file_roots: tuple[Path, ...]
    submission: dict[str, Any]
    selection: dict[str, Any]
    subject_master: dict[str, Any]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_optional(loader, run_id: str, default: dict[str, Any]) -> dict[str, Any]:
    try:
        loaded = loader(run_id)
    except FileNotFoundError:
        return default
    return loaded if isinstance(loaded, dict) else default


def _read_json_file(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temp.replace(path)


@contextmanager
def _inbox_claim_lock(runtime_root: Path, timeout_seconds: float = 0.5) -> Iterator[None]:
    inbox = ImageTaskInbox(runtime_root)
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    while True:
        with inbox._acquire_claim_lock() as acquired:
            if acquired:
                yield
                return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PackageReviewError(
                "image_job.active_in_progress",
                "图片任务队列正在领取或执行中，请稍后再试。",
            )
        time.sleep(min(0.02, remaining))


def package_file_roots(
    repo: FsRepo,
    run_id: str,
    seed_id: str,
    package_id: str,
) -> tuple[Path, ...]:
    return (
        repo.run_dir(run_id) / "image_generation" / "media" / seed_id,
        repo.runtime_root / "media_output" / package_id,
    )


def locate_package_files(runtime_root: Path, package_id: str) -> list[tuple[str, Path]]:
    if not _SAFE_ID.fullmatch(str(package_id or "")):
        return []
    root = runtime_root / "image_tasks"
    found: list[tuple[str, Path]] = []
    for lifecycle in LIFECYCLE_DIRS:
        candidate = root / lifecycle / f"{package_id}.json"
        if candidate.is_file():
            found.append((lifecycle, candidate))
    return found


def _matches_package_identity(
    run_id: str,
    seed_id: str,
    package_id: str,
    selection: dict[str, Any],
    subject_master: dict[str, Any],
    submission: dict[str, Any],
    payload: dict[str, Any],
) -> bool:
    if (
        not _SAFE_ID.fullmatch(str(run_id or ""))
        or not _SAFE_ID.fullmatch(str(seed_id or ""))
        or not _SAFE_ID.fullmatch(str(package_id or ""))
    ):
        return False
    if (
        submission.get("run_id") != run_id
        or submission.get("seed_id") != seed_id
        or submission.get("image_task_package_id") != package_id
    ):
        return False
    if not _same_identity(run_id, selection, subject_master):
        return False
    evidence = payload.get("evidence") if isinstance(payload.get("evidence"), dict) else {}
    subject = evidence.get("subject_master") if isinstance(evidence.get("subject_master"), dict) else {}
    locked_sku = evidence.get("locked_supplier_sku") if isinstance(evidence.get("locked_supplier_sku"), dict) else {}
    return bool(
        payload.get("package_id") == package_id
        and payload.get("run_id") == run_id
        and payload.get("seed_id") == seed_id
        and _same_identity(run_id, subject_master, subject)
        and subject_master.get("subject_master_sha256")
        and subject_master["subject_master_sha256"] == subject.get("subject_master_sha256")
        and locked_sku.get("supplier_sku_id") == subject_master.get("supplier_sku_id")
    )


def resolve_bound_package_for_seed(
    repo: FsRepo,
    run_id: str,
    seed_id: str,
    *,
    selection: dict[str, Any] | None,
    subject_master: dict[str, Any] | None,
    submission: dict[str, Any] | None,
) -> BoundPackage | None:
    selection = selection if isinstance(selection, dict) else {}
    subject_master = subject_master if isinstance(subject_master, dict) else {}
    submission = submission if isinstance(submission, dict) else {}
    package_id = str(submission.get("image_task_package_id") or "")
    if not _SAFE_ID.fullmatch(package_id):
        return None
    locations = locate_package_files(repo.runtime_root, package_id)
    if not locations:
        return None
    # Prioritize in_progress when inspecting so an actively running task is never misread as idle.
    in_progress = [entry for entry in locations if entry[0] == "in_progress"]
    lifecycle_dir, path = in_progress[0] if in_progress else locations[0]
    payload = _read_json_file(path)
    if payload is None:
        return None
    if not _matches_package_identity(
        run_id,
        seed_id,
        package_id,
        selection,
        subject_master,
        submission,
        payload,
    ):
        return None
    return BoundPackage(
        run_id=run_id,
        seed_id=seed_id,
        package_id=package_id,
        path=path,
        lifecycle_dir=lifecycle_dir,
        payload=payload,
        file_roots=package_file_roots(repo, run_id, seed_id, package_id),
        submission=submission,
        selection=selection,
        subject_master=subject_master,
    )


def resolve_bound_package_by_id(
    repo: FsRepo,
    run_id: str,
    package_id: str,
) -> BoundPackage | None:
    if not _SAFE_ID.fullmatch(str(run_id or "")) or not _SAFE_ID.fullmatch(str(package_id or "")):
        return None
    run_json = repo.run_dir(run_id) / "run.json"
    if not run_json.is_file():
        return None
    submissions = _read_optional(repo.load_upload_submissions, run_id, {}).get("items") or {}
    if not isinstance(submissions, dict):
        return None
    matched_seed_id = next(
        (
            str(seed_id)
            for seed_id, entry in submissions.items()
            if isinstance(entry, dict) and str(entry.get("image_task_package_id") or "") == package_id
        ),
        "",
    )
    if not matched_seed_id:
        return None
    selections = _read_optional(repo.load_supplier_sku_selections, run_id, {}).get("selections") or {}
    subjects = _read_optional(repo.load_subject_masters, run_id, {}).get("items") or {}
    subject_entry = subjects.get(matched_seed_id) if isinstance(subjects, dict) else None
    subject_master = (
        subject_entry.get("subject_master")
        if isinstance(subject_entry, dict) and isinstance(subject_entry.get("subject_master"), dict)
        else {}
    )
    return resolve_bound_package_for_seed(
        repo,
        run_id,
        matched_seed_id,
        selection=selections.get(matched_seed_id) if isinstance(selections, dict) else {},
        subject_master=subject_master,
        submission=submissions.get(matched_seed_id),
    )


def _file_sha256(path: Path) -> str | None:
    try:
        stat = path.stat()
        return _observed_digest(path, stat.st_mtime_ns, stat.st_size).lower()
    except OSError:
        return None


def resolve_package_slots(
    repo: FsRepo,
    bound: BoundPackage,
) -> dict[str, dict[str, Any]]:
    generated_media = bound.payload.get("generated_media")
    records = (
        generated_media.get("images")
        if isinstance(generated_media, dict) and isinstance(generated_media.get("images"), list)
        else []
    )
    by_slot: dict[str, dict[str, Any]] = {}
    for index, raw_record in enumerate(records):
        record = {"path": raw_record} if isinstance(raw_record, str) else raw_record
        if not isinstance(record, dict):
            continue
        slot_id = record.get("slot_id") or (SCENE_SLOTS[index] if index < len(SCENE_SLOTS) else None)
        if slot_id in SCENE_SLOTS:
            by_slot[str(slot_id)] = record

    resolved: dict[str, dict[str, Any]] = {}
    for ordinal, slot_id in enumerate(SCENE_SLOTS, start=1):
        row = by_slot.get(slot_id) or {}
        scoped = _scoped_image(row.get("path"), bound.file_roots, repo.runtime_root)
        digest = ""
        if scoped is not None:
            observed = _file_sha256(scoped)
            declared_sha = str(row.get("sha256") or "").strip().lower()
            if observed is None or (declared_sha and observed != declared_sha):
                scoped = None
            else:
                digest = observed
        resolved[slot_id] = {
            "slot_id": slot_id,
            "ordinal": ordinal,
            "record": row,
            "path": scoped,
            "sha256": digest,
        }
    return resolved


def validate_grid_checkpoint(
    repo: FsRepo,
    bound: BoundPackage,
) -> tuple[bool, str, dict[str, Any]]:
    checkpoint = bound.payload.get("grid_checkpoint")
    if not isinstance(checkpoint, dict):
        return False, "缺少旧 4×2 八宫格与白底主体锚点记录", {}
    raw_grid_path = str(checkpoint.get("raw_grid_path") or "").strip()
    raw_grid_sha = str(checkpoint.get("raw_grid_sha256") or "").strip().lower()
    anchor_path = str(checkpoint.get("white_anchor_path") or "").strip()
    anchor_sha = str(checkpoint.get("white_anchor_sha256") or "").strip().lower()
    if not (_SHA256_RE.fullmatch(raw_grid_sha) and _SHA256_RE.fullmatch(anchor_sha)):
        return False, "旧 4×2 八宫格或白底主体锚点缺少有效 SHA-256 摘要", {}
    scoped_grid = _scoped_image(raw_grid_path, bound.file_roots, repo.runtime_root)
    scoped_anchor = _scoped_image(anchor_path, bound.file_roots, repo.runtime_root)
    if scoped_grid is None or scoped_anchor is None:
        return False, "旧 4×2 八宫格或白底主体锚点文件缺失或超出当前商品目录作用域", {}
    actual_grid_sha = _file_sha256(scoped_grid)
    actual_anchor_sha = _file_sha256(scoped_anchor)
    if actual_grid_sha != raw_grid_sha or actual_anchor_sha != anchor_sha:
        return False, "旧 4×2 八宫格或白底主体锚点哈希校验未通过", {}
    return (
        True,
        "",
        {
            "raw_grid_path": str(scoped_grid),
            "raw_grid_sha256": actual_grid_sha,
            "white_anchor_path": str(scoped_anchor),
            "white_anchor_sha256": actual_anchor_sha,
            "staged_at": checkpoint.get("staged_at"),
        },
    )


def _validate_package_contract_for_requeue(payload: dict[str, Any], package_id: str) -> None:
    if payload.get("schema_version") not in {2, 3}:
        raise PackageReviewError(
            "image_job.package_contract_invalid",
            f"任务包 {package_id} 缺少有效的 schema_version（需要 2 或 3）。",
        )
    if payload.get("kind") != "ozon_product_image_generation_and_upload":
        raise PackageReviewError(
            "image_job.package_contract_invalid",
            f"任务包 {package_id} 类型不支持返修重入队。",
        )
    target = payload.get("store_target")
    if not isinstance(target, dict):
        raise PackageReviewError(
            "image_job.package_contract_invalid",
            f"任务包 {package_id} 缺少 store_target。",
        )
    try:
        import_task_id = int(target.get("seller_import_task_id") or 0)
    except (TypeError, ValueError):
        import_task_id = 0
    if import_task_id <= 0:
        raise PackageReviewError(
            "image_job.package_contract_invalid",
            f"任务包 {package_id} 缺少有效的 seller_import_task_id。",
        )
    try:
        product_id = int(target.get("product_id") or 0)
    except (TypeError, ValueError):
        product_id = 0
    binding_state = str(target.get("binding_state") or "").strip()
    if product_id <= 0 and not (
        payload.get("schema_version") == 3 and binding_state == "awaiting_ozon_product"
    ):
        raise PackageReviewError(
            "image_job.package_contract_invalid",
            f"任务包 {package_id} 缺少有效的商品绑定状态。",
        )
    if product_id > 0 and payload.get("schema_version") == 3 and binding_state != "bound":
        raise PackageReviewError(
            "image_job.package_contract_invalid",
            f"任务包 {package_id} 商品绑定状态不一致。",
        )
    contract = payload.get("generation_contract")
    if not isinstance(contract, dict):
        raise PackageReviewError(
            "image_job.package_contract_invalid",
            f"任务包 {package_id} 缺少 generation_contract。",
        )
    required_generation = {
        "generation_mode": "single_thread_8_grid",
        "grid_layout": "4x2",
        "public_media": "auto_quick_tunnel",
    }
    for field, expected in required_generation.items():
        if contract.get(field) != expected:
            raise PackageReviewError(
                "image_job.package_contract_invalid",
                f"任务包 {package_id} generation_contract.{field} 不符合单线程八宫格契约。",
            )
    identity = contract.get("identity_reference")
    if not isinstance(identity, dict):
        raise PackageReviewError(
            "image_job.package_contract_invalid",
            f"任务包 {package_id} 缺少 identity_reference 契约。",
        )
    required_identity = {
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
    for field, expected in required_identity.items():
        if identity.get(field) != expected:
            raise PackageReviewError(
                "image_job.package_contract_invalid",
                f"任务包 {package_id} identity_reference.{field} 不符合白底锚点契约。",
            )
    evidence = payload.get("evidence")
    if isinstance(evidence, dict) and evidence.get("ozon_reference_images"):
        raise PackageReviewError(
            "image_job.package_contract_invalid",
            f"任务包 {package_id} 不得将 Ozon 参考图传入生图契约。",
        )


def _is_package_active(payload: dict[str, Any], lifecycle_dir: str) -> bool:
    status = str(payload.get("status") or "")
    if lifecycle_dir == "in_progress" or status == "in_progress":
        return True
    has_assignment = isinstance(payload.get("assignment"), dict) and bool(payload.get("assignment"))
    if not has_assignment:
        return False
    return not (lifecycle_dir == "completed" and status == "completed")


def _is_package_reviewable_state(payload: dict[str, Any], lifecycle_dir: str) -> bool:
    if _is_package_active(payload, lifecycle_dir):
        return False
    status = str(payload.get("status") or lifecycle_dir)
    if status in {"completed", "awaiting_product"}:
        return True
    if status == "pending" and str(payload.get("resume_mode") or "") == "upload_only":
        return True
    return False


def _active_repair_request(payload: dict[str, Any], lifecycle_dir: str) -> dict[str, Any] | None:
    repair_request = payload.get("repair_request")
    if not isinstance(repair_request, dict):
        return None
    slot_ids = repair_request.get("slot_ids")
    if not isinstance(slot_ids, list) or not slot_ids:
        return None
    status = str(payload.get("status") or lifecycle_dir)
    if lifecycle_dir in {"grid_ready", "in_progress"} or status in {"grid_ready", "in_progress"}:
        return repair_request
    return None


def _feedback_map(repair_request: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if not isinstance(repair_request, dict):
        return {}
    raw_feedback = repair_request.get("feedback")
    mapped: dict[str, dict[str, Any]] = {}
    if isinstance(raw_feedback, list):
        for entry in raw_feedback:
            if isinstance(entry, dict) and entry.get("slot_id"):
                mapped[str(entry["slot_id"])] = entry
    elif isinstance(raw_feedback, dict):
        for slot_id, entry in raw_feedback.items():
            if isinstance(entry, dict):
                mapped[str(slot_id)] = {"slot_id": str(slot_id), **entry}
            elif isinstance(entry, str):
                mapped[str(slot_id)] = {"slot_id": str(slot_id), "note": entry}
    return mapped


def _slot_label(ordinal: int) -> str:
    if ordinal == 1:
        return "封面主图"
    if ordinal == 2:
        return "第二主图"
    return f"详情图 {ordinal - 2:02d}"


def project_package_image_job(
    repo: FsRepo,
    bound: BoundPackage,
) -> dict[str, Any]:
    payload = bound.payload
    package_status = str(payload.get("status") or bound.lifecycle_dir or "pending")
    resume_mode = str(payload.get("resume_mode") or "")
    if _is_package_active(payload, bound.lifecycle_dir):
        projected_status = "in_progress"
    elif package_status == "pending" and resume_mode == "upload_only":
        projected_status = "upload_only"
    else:
        projected_status = package_status

    active_repair = _active_repair_request(payload, bound.lifecycle_dir)
    active_repair_slots = {
        str(slot_id) for slot_id in (active_repair or {}).get("slot_ids", [])
    }
    frozen_map = (
        (active_repair or {}).get("frozen_sha256")
        if isinstance((active_repair or {}).get("frozen_sha256"), dict)
        else {}
    )
    feedback_by_slot = _feedback_map(active_repair)

    repair_history = payload.get("repair_history") if isinstance(payload.get("repair_history"), list) else []
    historical_counts: dict[str, int] = {slot_id: 0 for slot_id in SCENE_SLOTS}
    for item in repair_history:
        if isinstance(item, dict) and isinstance(item.get("slot_ids"), list):
            for slot_id in item["slot_ids"]:
                if slot_id in historical_counts:
                    historical_counts[slot_id] += 1

    resolved_slots = resolve_package_slots(repo, bound)
    all_eight_present = all(resolved_slots[slot_id]["path"] is not None for slot_id in SCENE_SLOTS)
    grid_ok, grid_reason, normalized_grid = validate_grid_checkpoint(repo, bound)
    reviewable_state = _is_package_reviewable_state(payload, bound.lifecycle_dir)

    can_approve = bool(reviewable_state and all_eight_present and not active_repair)
    can_repair = bool(reviewable_state and all_eight_present and grid_ok and not active_repair)
    repair_blocked_reason = ""
    if not can_repair:
        if _is_package_active(payload, bound.lifecycle_dir):
            repair_blocked_reason = "任务包正在执行中，暂不可发起返修"
        elif active_repair:
            repair_blocked_reason = "当前已有待执行的局部返修任务"
        elif not reviewable_state:
            repair_blocked_reason = "当前任务包尚未产出完整可审核的 8 张成图"
        elif not all_eight_present:
            repair_blocked_reason = "缺少完整有效的 8 张已绑定槽位图片"
        elif not grid_ok:
            repair_blocked_reason = grid_reason

    media_revision = int(payload.get("media_revision") or 1)
    review_approval = payload.get("review_approval") if isinstance(payload.get("review_approval"), dict) else None
    review_approved = bool(
        review_approval
        and review_approval.get("status") == "approved"
        and int(review_approval.get("media_revision") or 1) == media_revision
        and not active_repair
    )
    verification = (payload.get("result") or {}).get("media_verification") if isinstance(payload.get("result"), dict) else {}
    gallery_confirmed = bool(
        package_status == "completed"
        and not active_repair
        and isinstance(verification, dict)
        and verification.get("gallery_confirmed") is True
    )

    slots: list[dict[str, Any]] = []
    for ordinal, slot_id in enumerate(SCENE_SLOTS, start=1):
        slot_info = resolved_slots[slot_id]
        scoped_path: Path | None = slot_info["path"]
        is_repair_pending = slot_id in active_repair_slots
        if is_repair_pending:
            slot_status = "repair_pending"
        elif scoped_path is not None:
            slot_status = "accepted"
        else:
            slot_status = "pending"
        slot_feedback = feedback_by_slot.get(slot_id) or {}
        file_url = (
            f"/api/batches/{quote(bound.run_id)}/image-job/{quote(bound.package_id)}/slot/{quote(slot_id)}/file"
            if scoped_path is not None
            else None
        )
        media_proof_url = (
            f"/api/batches/{quote(bound.run_id)}/media-proof/{quote(bound.seed_id)}/frame/{ordinal}"
            if scoped_path is not None
            else None
        )
        slots.append(
            {
                "slot_id": slot_id,
                "ordinal": ordinal,
                "role": "main" if ordinal <= 2 else "detail",
                "label": _slot_label(ordinal),
                "status": slot_status,
                "accepted_path": str(scoped_path) if scoped_path is not None else None,
                "file_url": file_url,
                "media_proof_url": media_proof_url,
                "sha256": slot_info["sha256"],
                "attempt_count": media_revision,
                "repair_count": historical_counts[slot_id],
                "review_issue_code": slot_feedback.get("issue_code") if is_repair_pending else None,
                "review_note": str(slot_feedback.get("note") or "") if is_repair_pending else "",
                "review_requested_at": (
                    slot_feedback.get("requested_at") or (active_repair or {}).get("requested_at")
                    if is_repair_pending
                    else None
                ),
                "frozen": bool(active_repair and slot_id in frozen_map),
                "can_repair": bool(can_repair and slot_status == "accepted"),
            }
        )

    return {
        "job_id": bound.package_id,
        "package_id": bound.package_id,
        "source": "image_task_package",
        "run_id": bound.run_id,
        "seed_id": bound.seed_id,
        "status": projected_status,
        "package_status": package_status,
        "lifecycle_dir": bound.lifecycle_dir,
        "resume_mode": resume_mode or None,
        "media_revision": media_revision,
        "has_valid_grid_anchor": grid_ok,
        "grid_checkpoint": normalized_grid if grid_ok else None,
        "repair_request": deepcopy(active_repair),
        "repair_history_count": len(repair_history),
        "review_approval": deepcopy(review_approval) if review_approved else None,
        "review_approved": review_approved,
        "gallery_confirmed": gallery_confirmed,
        "can_approve": can_approve,
        "can_repair": can_repair,
        "repair_blocked_reason": repair_blocked_reason,
        "can_stop": False,
        "can_resume": False,
        "slots": slots,
        "attempts": [],
    }


def resolve_package_slot_asset(
    repo: FsRepo,
    run_id: str,
    package_id: str,
    slot_id: str,
) -> tuple[Path, str] | None:
    bound = resolve_bound_package_by_id(repo, run_id, package_id)
    if bound is None:
        return None
    if slot_id not in SCENE_SLOTS:
        raise PackageReviewError("image_asset.not_ready", "The requested image slot has no accepted output.")
    slots = resolve_package_slots(repo, bound)
    scoped_path: Path | None = slots[slot_id]["path"]
    if scoped_path is None:
        raise PackageReviewError("image_asset.not_ready", "The requested image slot has no accepted output.")
    content_type = _IMAGE_TYPES.get(scoped_path.suffix.lower())
    if content_type is None:
        raise PackageReviewError("image_asset.type_invalid", "The accepted output is not a supported image type.")
    return scoped_path, content_type


def _normalize_repairs(repairs: list[dict[str, Any]]) -> list[dict[str, str]]:
    if not isinstance(repairs, list) or not repairs:
        raise PackageReviewError(
            "image_job.repair_selection_invalid",
            "At least one image slot must be selected for repair.",
        )
    normalized: list[dict[str, str]] = []
    seen_slots: set[str] = set()
    for repair in repairs:
        if not isinstance(repair, dict):
            raise PackageReviewError(
                "image_job.repair_selection_invalid",
                "Every image repair selection must be an object.",
            )
        slot_id = str(repair.get("slot_id") or "").strip()
        if not slot_id or slot_id in seen_slots:
            raise PackageReviewError(
                "image_job.repair_selection_invalid",
                "Image repair slots must be present and unique.",
            )
        if slot_id not in SCENE_SLOTS:
            raise PackageReviewError(
                "image_job.repair_slot_invalid",
                f"Unsupported image slot for repair: {slot_id}",
            )
        issue_code = str(repair.get("issue_code") or "").strip()
        note_value = repair.get("note", "")
        if not isinstance(note_value, str):
            raise PackageReviewError(
                "image_job.repair_feedback_invalid",
                "Image repair notes must be text.",
            )
        note = note_value.strip()
        if issue_code not in REPAIR_ISSUE_CODES:
            raise PackageReviewError(
                "image_job.repair_feedback_invalid",
                "Image repair issue_code is not supported.",
            )
        if len(note) > MAX_REVIEW_NOTE_LENGTH:
            raise PackageReviewError(
                "image_job.repair_feedback_invalid",
                f"Image repair notes must not exceed {MAX_REVIEW_NOTE_LENGTH} characters.",
            )
        if issue_code == "other" and not note:
            raise PackageReviewError(
                "image_job.repair_feedback_invalid",
                "A note is required when the image repair issue is other.",
            )
        seen_slots.add(slot_id)
        normalized.append({"slot_id": slot_id, "issue_code": issue_code, "note": note})
    return normalized


def _lock_and_reload_bound_package(
    repo: FsRepo,
    run_id: str,
    package_id: str,
) -> BoundPackage:
    bound = resolve_bound_package_by_id(repo, run_id, package_id)
    if bound is None:
        raise PackageReviewError("image_job.not_found", "The image job was not found in this batch.")
    locations = locate_package_files(repo.runtime_root, package_id)
    if not locations:
        raise PackageReviewError("image_job.not_found", "The image job was not found in this batch.")
    if any(lifecycle == "in_progress" for lifecycle, _ in locations):
        raise PackageReviewError(
            "image_job.active_in_progress",
            "当前图片任务包正在执行中，无法修改或发起返修，请等待当前任务完成后再试。",
        )
    if len(locations) > 1:
        raise PackageReviewError(
            "image_job.package_state_conflict",
            "图片任务包同时存在于多个队列目录，已拒绝修改以避免状态冲突。",
        )
    if _is_package_active(bound.payload, bound.lifecycle_dir):
        raise PackageReviewError(
            "image_job.active_in_progress",
            "当前图片任务包正在执行中，无法修改或发起返修，请等待当前任务完成后再试。",
        )
    declared_status = str(bound.payload.get("status") or "")
    if declared_status != bound.lifecycle_dir:
        raise PackageReviewError(
            "image_job.package_state_conflict",
            f"图片任务包状态 ({declared_status}) 与所在目录 ({bound.lifecycle_dir}) 不一致。",
        )
    return bound


def _requires_repaired_media_approval(payload: dict[str, Any]) -> bool:
    repaired_approval = payload.get("repaired_media_approval")
    if isinstance(repaired_approval, dict) and repaired_approval:
        if repaired_approval.get("required") is True:
            return True
        state = str(
            repaired_approval.get("status") or repaired_approval.get("state") or ""
        ).strip().casefold()
        if state in {"required", "pending", "awaiting_approval", "pending_approval", "approved"}:
            return True
    for container in (payload.get("repair_request"), payload.get("repair"), payload):
        if not isinstance(container, dict):
            continue
        for flag in (
            "require_explicit_approval",
            "requires_explicit_approval",
            "explicit_approval_required",
            "require_approval",
            "requires_approval",
            "approval_required",
            "require_repaired_approval",
            "requires_repaired_approval",
            "require_review_approval",
            "requires_review_approval",
            "review_approval_required",
            "require_approval_before_upload",
            "manual_approval_required",
        ):
            if container.get(flag) is True:
                return True
        for status_key in ("approval_status", "approval_state", "repaired_approval_status"):
            state = str(container.get(status_key) or "").strip().casefold()
            if state in {"required", "pending", "awaiting_approval", "pending_approval"}:
                return True
    return False


def _validate_current_repair_frozen_slots(
    payload: dict[str, Any],
    media_revision: int,
    slot_sha256: dict[str, str],
) -> None:
    repair_request = payload.get("repair_request")
    if not isinstance(repair_request, dict):
        return
    raw_revision = repair_request.get("revision")
    if raw_revision is not None:
        try:
            if int(raw_revision) != media_revision:
                return
        except (TypeError, ValueError):
            return
    frozen_sha256 = repair_request.get("frozen_sha256")
    if not isinstance(frozen_sha256, dict):
        return
    repair_slot_ids = {
        str(slot_id).strip()
        for slot_id in (repair_request.get("slot_ids") or [])
        if str(slot_id).strip()
    }
    mismatched = [
        slot_id
        for slot_id, expected_sha in frozen_sha256.items()
        if slot_id in SCENE_SLOTS
        and slot_id not in repair_slot_ids
        and str(expected_sha or "").strip().lower() != slot_sha256.get(slot_id, "")
    ]
    if mismatched:
        raise PackageReviewError(
            "image_job.approval_invalid",
            f"冻结槽位哈希与当前成图不一致，无法确认通过：{', '.join(mismatched)}",
        )


def _has_staged_video_media(payload: dict[str, Any]) -> bool:
    generated_media = payload.get("generated_media")
    if not isinstance(generated_media, dict):
        return False
    video = str(generated_media.get("video") or "").strip()
    video_cover = str(generated_media.get("video_cover") or "").strip()
    return bool(video and video_cover)


def approve_bound_package(
    repo: FsRepo,
    run_id: str,
    package_id: str,
) -> dict[str, Any]:
    with _inbox_claim_lock(repo.runtime_root):
        bound = _lock_and_reload_bound_package(repo, run_id, package_id)
        if not _is_package_reviewable_state(bound.payload, bound.lifecycle_dir):
            raise PackageReviewError(
                "image_job.approval_invalid",
                "当前图片任务包尚未产出完整可审核的 8 张成图，无法确认通过。",
            )
        if _active_repair_request(bound.payload, bound.lifecycle_dir):
            raise PackageReviewError(
                "image_job.approval_invalid",
                "当前任务包仍有待执行的返修请求，无法确认通过。",
            )
        resolved_slots = resolve_package_slots(repo, bound)
        missing_slots = [slot_id for slot_id in SCENE_SLOTS if resolved_slots[slot_id]["path"] is None]
        if missing_slots:
            raise PackageReviewError(
                "image_job.approval_invalid",
                f"缺少有效的 8 张成图，无法确认通过：{', '.join(missing_slots)}",
            )
        slot_sha256 = {slot_id: resolved_slots[slot_id]["sha256"] for slot_id in SCENE_SLOTS}
        payload = deepcopy(bound.payload)
        media_revision = int(payload.get("media_revision") or 1)
        _validate_current_repair_frozen_slots(payload, media_revision, slot_sha256)

        emit_repaired_approval = bool(
            bound.lifecycle_dir == "pending"
            and str(payload.get("resume_mode") or "") == "upload_only"
            and _requires_repaired_media_approval(payload)
        )
        if emit_repaired_approval and not _has_staged_video_media(payload):
            raise PackageReviewError(
                "image_job.approval_invalid",
                "当前返修任务包缺少完整的轮播视频或视频封面，无法确认通过。",
            )

        approved_at = _utc_now()
        approval = {
            "status": "approved",
            "approved_at": approved_at,
            "approved_by": "workbench_user",
            "media_revision": media_revision,
            "accepted_image_count": len(SCENE_SLOTS),
            "slot_sha256": slot_sha256,
            "store_action_performed": False,
        }
        payload["review_approval"] = approval
        repaired_approval: dict[str, Any] | None = None
        if emit_repaired_approval:
            # Emit the scheduler's canonical repaired_media_approval record in the same
            # atomic write under the already-held _inbox_claim_lock (avoiding nested
            # non-reentrant lock acquisition via ImageTaskInbox.approve_repaired_media).
            existing_repaired = payload.get("repaired_media_approval")
            repaired_approval = (
                dict(existing_repaired) if isinstance(existing_repaired, dict) else {}
            )
            repaired_approval.update(
                {
                    "required": True,
                    "approved": True,
                    "status": "approved",
                    "approved_by": "workbench_user",
                    "approved_at": approved_at,
                    "media_revision": media_revision,
                    "slot_sha256": dict(slot_sha256),
                }
            )
            media_ready_at = str(payload.get("media_ready_at") or "").strip()
            if media_ready_at and not str(repaired_approval.get("staged_at") or "").strip():
                repaired_approval["staged_at"] = media_ready_at
            payload["repaired_media_approval"] = repaired_approval

        _write_json_atomic(bound.path, payload)
        updated_bound = BoundPackage(
            run_id=bound.run_id,
            seed_id=bound.seed_id,
            package_id=bound.package_id,
            path=bound.path,
            lifecycle_dir=bound.lifecycle_dir,
            payload=payload,
            file_roots=bound.file_roots,
            submission=bound.submission,
            selection=bound.selection,
            subject_master=bound.subject_master,
        )
        response = {
            "image_job": project_package_image_job(repo, updated_bound),
            "seed_id": bound.seed_id,
            "package_id": bound.package_id,
            "review_approval": approval,
        }
        if repaired_approval is not None:
            response["repaired_media_approval"] = repaired_approval
        return response


def request_bound_package_repairs(
    repo: FsRepo,
    run_id: str,
    package_id: str,
    repairs: list[dict[str, Any]],
) -> dict[str, Any]:
    normalized = _normalize_repairs(repairs)
    with _inbox_claim_lock(repo.runtime_root):
        bound = _lock_and_reload_bound_package(repo, run_id, package_id)
        if not _is_package_reviewable_state(bound.payload, bound.lifecycle_dir):
            raise PackageReviewError(
                "image_job.repair_not_reviewable",
                "当前图片任务包尚未产出完整可审核的 8 张成图，暂不能发起返修。",
            )
        if _active_repair_request(bound.payload, bound.lifecycle_dir):
            raise PackageReviewError(
                "image_job.repair_not_reviewable",
                "当前图片任务包已有待执行的局部返修任务。",
            )
        _validate_package_contract_for_requeue(bound.payload, bound.package_id)
        grid_ok, grid_reason, _ = validate_grid_checkpoint(repo, bound)
        if not grid_ok:
            raise PackageReviewError(
                "image_job.grid_checkpoint_invalid",
                grid_reason,
            )
        resolved_slots = resolve_package_slots(repo, bound)
        missing_slots = [slot_id for slot_id in SCENE_SLOTS if resolved_slots[slot_id]["path"] is None]
        if missing_slots:
            raise PackageReviewError(
                "image_job.repair_media_incomplete",
                f"当前任务包缺少完整有效的 8 张已验收图片，无法冻结未返修槽位：{', '.join(missing_slots)}",
            )

        slot_ids = [entry["slot_id"] for entry in normalized]
        selected_set = set(slot_ids)
        frozen_sha256 = {
            slot_id: resolved_slots[slot_id]["sha256"]
            for slot_id in SCENE_SLOTS
            if slot_id not in selected_set
        }
        requested_at = _utc_now()
        feedback = [
            {
                "slot_id": entry["slot_id"],
                "issue_code": entry["issue_code"],
                "note": entry["note"],
                "requested_at": requested_at,
            }
            for entry in normalized
        ]

        payload = deepcopy(bound.payload)
        prior_revision = int(payload.get("media_revision") or 1)
        next_revision = prior_revision + 1
        history_entry = {
            "revision": prior_revision,
            "requested_at": requested_at,
            "previous_status": str(payload.get("status") or bound.lifecycle_dir),
            "previous_resume_mode": payload.get("resume_mode"),
            "completed_at": payload.get("completed_at"),
            "media_ready_at": payload.get("media_ready_at"),
            "awaiting_product_since": payload.get("awaiting_product_since"),
            "result": deepcopy(payload.get("result")),
            "upload_progress": deepcopy(payload.get("upload_progress")),
            "upload_checked_at": payload.get("upload_checked_at"),
            "review_approval": deepcopy(payload.get("review_approval")),
            "repaired_media_approval": deepcopy(payload.get("repaired_media_approval")),
            "generated_media": deepcopy(payload.get("generated_media")),
            "slot_ids": list(slot_ids),
            "frozen_sha256": dict(frozen_sha256),
            "feedback": deepcopy(feedback),
        }
        repair_history = payload.get("repair_history")
        if not isinstance(repair_history, list):
            repair_history = []
        repair_history.append(history_entry)
        payload["repair_history"] = repair_history

        # Clear obsolete upload progress, prior terminal state, and any prior approval
        # records so the repaired revision runs cleanly through grid_crop -> stage_media ->
        # explicit UI approval -> upload_only without stale approvals unlocking it.
        for obsolete_field in (
            "upload_progress",
            "upload_checked_at",
            "assignment",
            "resume_mode",
            "completed_at",
            "result",
            "review_approval",
            "repaired_media_approval",
            "explicit_approval",
            "repaired_approval",
            "upload_approval",
            "approval",
            "approval_status",
            "approval_state",
            "repaired_approval_status",
            "explicitly_approved",
            "repaired_images_approved",
            "repaired_media_approved",
            "awaiting_product_since",
        ):
            payload.pop(obsolete_field, None)

        payload["status"] = "grid_ready"
        payload["media_revision"] = next_revision
        payload["repair_request"] = {
            "slot_ids": list(slot_ids),
            "frozen_sha256": dict(frozen_sha256),
            "feedback": deepcopy(feedback),
            "requested_at": requested_at,
            "revision": next_revision,
            "require_explicit_approval": True,
        }

        destination = repo.runtime_root / "image_tasks" / "grid_ready" / bound.path.name
        _write_json_atomic(destination, payload)
        if bound.path.resolve() != destination.resolve():
            bound.path.unlink(missing_ok=True)

        # Preserve all store submission business receipts while updating package status/path.
        submissions_doc = _read_optional(
            repo.load_upload_submissions,
            run_id,
            {"run_id": run_id, "items": {}},
        )
        items = submissions_doc.setdefault("items", {})
        if isinstance(items, dict) and isinstance(items.get(bound.seed_id), dict):
            updated_submission = dict(items[bound.seed_id])
            updated_submission["image_task_package_status"] = "grid_ready"
            updated_submission["image_task_package_path"] = str(destination.resolve())
            items[bound.seed_id] = updated_submission
            submissions_doc["updated_at"] = requested_at
            repo.save_upload_submissions(run_id, submissions_doc)
        else:
            updated_submission = dict(bound.submission)

        updated_bound = BoundPackage(
            run_id=bound.run_id,
            seed_id=bound.seed_id,
            package_id=bound.package_id,
            path=destination,
            lifecycle_dir="grid_ready",
            payload=payload,
            file_roots=bound.file_roots,
            submission=updated_submission,
            selection=bound.selection,
            subject_master=bound.subject_master,
        )
        return {
            "image_job": project_package_image_job(repo, updated_bound),
            "seed_id": bound.seed_id,
            "package_id": bound.package_id,
            "repairs": feedback,
            "repair_request": deepcopy(payload["repair_request"]),
            "package_path": str(destination.resolve()),
        }
