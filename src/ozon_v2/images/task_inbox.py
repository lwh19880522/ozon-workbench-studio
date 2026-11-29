from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import threading
from typing import Any


class ImageTaskInboxError(RuntimeError):
    pass


_STATUSES = (
    "pending",
    "in_progress",
    "grid_ready",
    "awaiting_product",
    "completed",
    "failed",
)
_CANONICAL_SLOT_IDS = (
    "main_01",
    "main_02",
    "detail_01",
    "detail_02",
    "detail_03",
    "detail_04",
    "detail_05",
    "detail_06",
)
_CANONICAL_SLOT_SET = frozenset(_CANONICAL_SLOT_IDS)
_FROZEN_ALLOWED_KEYS = _CANONICAL_SLOT_SET | frozenset({"white_anchor", "raw_grid"})
_SHA256_RE = re.compile(r"[0-9a-fA-F]{64}")
_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[Path, threading.Lock] = {}


class ImageTaskInbox:
    def __init__(self, runtime_root: str | Path) -> None:
        self.root = Path(runtime_root) / "image_tasks"

    def directory(self, status: str) -> Path:
        if status not in _STATUSES:
            raise ImageTaskInboxError(f"Unsupported image task status: {status}")
        path = self.root / status
        path.mkdir(parents=True, exist_ok=True)
        return path

    def status(self) -> dict[str, Any]:
        counts = {
            status: len(list(self.directory(status).glob("*.json")))
            for status in _STATUSES
        }
        return {"root": str(self.root.resolve()), "counts": counts}

    def claim_next(self, run_id: str | None = None) -> dict[str, Any] | None:
        requested_run_id: str | None = None
        if run_id is not None:
            requested_run_id = str(run_id).strip()
            if not requested_run_id:
                raise ImageTaskInboxError("claim_next run_id must be non-empty.")

        pending = self.directory("pending")
        in_progress = self.directory("in_progress")
        grid_ready = self.directory("grid_ready")
        self.directory("failed")

        with self.claim_lock() as acquired:
            if not acquired or any(in_progress.glob("*.json")):
                return None

            grouped: dict[str, list[tuple[Path, dict[str, Any]]]] = {}
            for lifecycle in (pending, grid_ready):
                for source in sorted(lifecycle.glob("*.json")):
                    try:
                        payload = _read_json(source)
                    except ImageTaskInboxError:
                        if requested_run_id is not None:
                            continue
                        raise
                    candidate_run_id = str(payload.get("run_id") or "").strip()
                    if requested_run_id is not None:
                        if candidate_run_id != requested_run_id:
                            continue
                        _validate_package_contract(payload, source.stem)
                    grouped.setdefault(candidate_run_id, []).append((source, payload))

            if not grouped:
                return None

            ordered_runs = sorted(
                grouped.items(),
                key=lambda entry: min(
                    (
                        str(item[1].get("batch_created_at") or item[1].get("created_at") or ""),
                        str(item[1].get("created_at") or ""),
                        item[0].name,
                    )
                    for item in entry[1]
                ),
            )

            selected: tuple[str, Path, dict[str, Any]] | None = None
            for active_run_id, active_candidates in ordered_runs:
                if requested_run_id is None:
                    for source, payload in active_candidates:
                        _validate_package_contract(payload, source.stem)

                crop = [c for c in active_candidates if c[0].parent.name == "grid_ready"]
                gen = [
                    c
                    for c in active_candidates
                    if c[0].parent.name == "pending"
                    and str(c[1].get("resume_mode") or "") != "upload_only"
                ]
                upload = [
                    c
                    for c in active_candidates
                    if c[0].parent.name == "pending"
                    and str(c[1].get("resume_mode") or "") == "upload_only"
                ]

                if crop:
                    phase, phase_candidates = "grid_crop", crop
                elif gen:
                    phase, phase_candidates = "grid_generation", gen
                elif upload:
                    if self._has_unready_failed_package(active_run_id):
                        continue
                    eligible = [c for c in upload if not _awaiting_explicit_approval(c[1])]
                    if not eligible:
                        continue
                    phase, phase_candidates = "upload_only", eligible
                else:
                    continue

                source, payload = min(
                    phase_candidates,
                    key=lambda item: (str(item[1].get("created_at") or ""), item[0].name),
                )
                expected_status = "grid_ready" if phase == "grid_crop" else "pending"
                if payload.get("status") != expected_status:
                    raise ImageTaskInboxError(
                        f"Package {source.stem} is not {expected_status}: {payload.get('status')}"
                    )
                selected = (phase, source, payload)
                break

            if selected is None:
                return None

            phase, source, payload = selected
            target = in_progress / source.name
            try:
                source.replace(target)
            except FileNotFoundError:
                return None

            payload["status"] = "in_progress"
            payload["assignment"] = {
                "executor": "ozon-product-media-generator",
                "execution_mode": "single_thread",
                "phase": phase,
                "claimed_at": _utc_now(),
            }
            _write_json(target, payload)
            return {**payload, "package_path": str(target.resolve())}

    def stage_grid(self, package_id: str, checkpoint: dict[str, Any]) -> dict[str, Any]:
        payload, source = self._claimed_package(package_id)
        self._require_phase(payload, package_id, "grid_generation")
        normalized: dict[str, str] = {}
        for field in ("raw_grid_path", "white_anchor_path"):
            value = str(checkpoint.get(field) or "").strip()
            if not value or not Path(value).is_absolute():
                raise ImageTaskInboxError(f"Grid checkpoint {field} must be an absolute path.")
            normalized[field] = value
        for field in ("raw_grid_sha256", "white_anchor_sha256"):
            normalized[field] = _normalize_sha256(checkpoint.get(field), f"Grid checkpoint {field}")
        normalized["staged_at"] = _utc_now()
        payload["status"] = "grid_ready"
        payload["grid_checkpoint"] = normalized
        payload.pop("assignment", None)
        return self._move_package(source, "grid_ready", payload)

    def stage_media(self, package_id: str, generated_media: dict[str, Any]) -> dict[str, Any]:
        payload, source = self._claimed_package(package_id)
        self._require_phase(payload, package_id, "grid_crop")
        normalized_media = _normalize_generated_media(generated_media, require_video=True)
        _validate_repair_staging(payload, normalized_media)

        now = _utc_now()
        if "upload_progress" in payload:
            payload.setdefault("upload_history", []).append(
                {"archived_at": now, "upload_progress": payload.pop("upload_progress")}
            )
        payload["status"] = "pending"
        payload["resume_mode"] = "upload_only"
        payload["media_ready_at"] = now
        payload["generated_media"] = normalized_media
        # Any newly staged revision invalidates prior review/repaired approvals.
        payload.pop("review_approval", None)
        if _repair_requires_explicit_approval(payload):
            payload["repaired_media_approval"] = {
                "required": True,
                "approved": False,
                "status": "awaiting_approval",
                "staged_at": now,
                "media_revision": int(payload.get("media_revision") or 1),
            }
        else:
            payload.pop("repaired_media_approval", None)
        payload.pop("assignment", None)
        return self._move_package(source, "pending", payload)

    def approve_repaired_media(
        self,
        package_id: str,
        *,
        approved_by: str = "user",
        note: str = "",
    ) -> dict[str, Any]:
        safe_id = _package_id(package_id)
        approver = str(approved_by or "").strip()
        if not approver:
            raise ImageTaskInboxError("Explicit approval requires a non-empty approver.")
        source = self.directory("pending") / f"{safe_id}.json"
        if not source.is_file():
            raise ImageTaskInboxError(f"Pending package is missing for approval: {safe_id}")
        payload = _read_json(source)
        _validate_package_contract(payload, safe_id)
        if (
            payload.get("status") != "pending"
            or str(payload.get("resume_mode") or "") != "upload_only"
            or not _has_complete_staged_media(payload)
        ):
            raise ImageTaskInboxError(f"Package {safe_id} is not staged for upload approval.")
        slot_digests = _staged_slot_digests(payload.get("generated_media"))
        if slot_digests == {}:
            raise ImageTaskInboxError(f"Package {safe_id} staged media hashes are inconsistent.")
        existing = payload.get("repaired_media_approval")
        record = dict(existing) if isinstance(existing, dict) else {}
        record.update(
            {
                "required": True,
                "approved": True,
                "status": "approved",
                "approved_by": approver,
                "approved_at": _utc_now(),
                "media_revision": int(payload.get("media_revision") or 1),
            }
        )
        if slot_digests:
            record["slot_sha256"] = slot_digests
        cleaned_note = str(note or "").strip()
        if cleaned_note:
            record["note"] = cleaned_note
        payload["repaired_media_approval"] = record
        _write_json(source, payload)
        return {**payload, "package_path": str(source.resolve())}

    def record_upload_progress(self, package_id: str, progress: dict[str, Any]) -> dict[str, Any]:
        payload, source = self._claimed_package(package_id)
        self._require_phase(payload, package_id, "upload_only")
        payload["upload_progress"] = dict(progress)
        payload["upload_checked_at"] = _utc_now()
        _write_json(source, payload)
        return payload

    def complete(self, package_id: str, receipt: dict[str, Any]) -> dict[str, Any]:
        payload, source = self._claimed_package(package_id)
        self._require_phase(payload, package_id, "upload_only")
        payload["status"] = "completed"
        payload["completed_at"] = _utc_now()
        payload["result"] = dict(receipt)
        return self._move_package(source, "completed", payload)

    def await_product(self, package_id: str, generated_media: dict[str, Any]) -> dict[str, Any]:
        payload, source = self._claimed_package(package_id)
        self._require_phase(payload, package_id, "upload_only")
        if int((payload.get("store_target") or {}).get("product_id") or 0) > 0:
            raise ImageTaskInboxError(f"Package {package_id} is already bound to an Ozon product.")
        if not isinstance(generated_media, dict):
            raise ImageTaskInboxError("Deferred upload requires generated_media mapping.")
        images = generated_media.get("images")
        if not isinstance(images, list) or len(images) != 8:
            raise ImageTaskInboxError("Deferred upload requires exactly eight generated images.")
        existing_media = payload.get("generated_media")
        merged_media = dict(generated_media)
        if merged_media.get("manifest") is not None:
            merged_media["manifest"] = _normalize_manifest(merged_media["manifest"])
        elif isinstance(existing_media, dict) and existing_media.get("manifest") is not None:
            merged_media["manifest"] = deepcopy(existing_media["manifest"])
        else:
            merged_media.pop("manifest", None)
        payload["status"] = "awaiting_product"
        payload["awaiting_product_since"] = _utc_now()
        payload["generated_media"] = merged_media
        payload.pop("assignment", None)
        return self._move_package(source, "awaiting_product", payload)

    def fail(self, package_id: str, reason: str) -> dict[str, Any]:
        payload, source = self._claimed_package(package_id)
        payload["status"] = "failed"
        payload["failed_at"] = _utc_now()
        payload["failure"] = {"reason": str(reason or "").strip() or "unknown"}
        return self._move_package(source, "failed", payload)

    def resume_failed(self, package_id: str, authorization: str) -> dict[str, Any]:
        """Explicit operator restart; retain prior failure and valid checkpoints."""
        if not str(authorization or "").strip():
            raise ImageTaskInboxError(
                "A recorded operator authorization is required to resume a failed package."
            )
        safe_id = _package_id(package_id)
        source = self.directory("failed") / f"{safe_id}.json"
        if not source.is_file():
            raise ImageTaskInboxError(f"Failed package is missing: {safe_id}")
        payload = _read_json(source)
        _validate_package_contract(payload, safe_id)
        if payload.get("status") != "failed":
            raise ImageTaskInboxError("Only a failed package can be explicitly resumed.")
        for status in ("pending", "grid_ready", "in_progress", "awaiting_product", "completed"):
            if (self.directory(status) / source.name).exists():
                raise ImageTaskInboxError(f"Package already exists in {status}: {safe_id}")
        old_phase = str((payload.get("assignment") or {}).get("phase") or "")
        return_status = "grid_ready" if old_phase == "grid_crop" else "pending"
        payload.setdefault("restart_history", []).append(
            {
                "authorized_at": _utc_now(),
                "authorization": authorization.strip(),
                "failed_at": payload.get("failed_at"),
                "failure": payload.get("failure"),
                "previous_assignment": payload.get("assignment"),
            }
        )
        payload["status"] = return_status
        for field in ("failed_at", "failure", "assignment"):
            payload.pop(field, None)
        return self._move_package(source, return_status, payload)

    def release(self, package_id: str, reason: str) -> dict[str, Any]:
        payload, source = self._claimed_package(package_id)
        phase = str((payload.get("assignment") or {}).get("phase") or "")
        return_status = "grid_ready" if phase == "grid_crop" else "pending"
        payload["status"] = return_status
        payload["last_release"] = {
            "executor": "ozon-product-media-generator",
            "released_at": _utc_now(),
            "reason": str(reason or "").strip() or "released",
        }
        payload.pop("assignment", None)
        return self._move_package(source, return_status, payload)

    def load_in_progress(self, package_id: str) -> dict[str, Any]:
        payload, source = self._claimed_package(package_id)
        _validate_package_contract(payload, source.stem)
        return {**payload, "package_path": str(source.resolve())}

    @contextmanager
    def claim_lock(self) -> Iterator[bool]:
        """Acquire the non-blocking in-process and OS queue lock; yields True if acquired."""
        self.root.mkdir(parents=True, exist_ok=True)
        lock_path = (self.root / ".claim.lock").resolve()
        thread_lock = _thread_lock_for(lock_path)
        if not thread_lock.acquire(blocking=False):
            yield False
            return

        lock_fd: int | None = None
        os_locked = False
        try:
            try:
                lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
                if os.name == "nt":
                    import msvcrt

                    os.lseek(lock_fd, 0, os.SEEK_SET)
                    msvcrt.locking(lock_fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    try:
                        if os.fstat(lock_fd).st_ino != os.stat(lock_path).st_ino:
                            raise OSError("Lock file rotated before acquisition.")
                    except OSError:
                        with suppress(OSError):
                            fcntl.flock(lock_fd, fcntl.LOCK_UN)
                        raise
                os_locked = True
            except OSError:
                if lock_fd is not None:
                    with suppress(OSError):
                        os.close(lock_fd)
                    lock_fd = None
                yield False
                return

            with suppress(OSError):
                owner = (
                    json.dumps(
                        {"pid": os.getpid(), "acquired_at": _utc_now()},
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                    + "\n"
                ).encode("utf-8")
                os.lseek(lock_fd, 0, os.SEEK_SET)
                os.ftruncate(lock_fd, 0)
                os.write(lock_fd, owner)

            yield True
        finally:
            if lock_fd is not None:
                if os_locked and os.name == "nt":
                    import msvcrt

                    with suppress(OSError):
                        os.lseek(lock_fd, 0, os.SEEK_SET)
                        msvcrt.locking(lock_fd, msvcrt.LK_UNLCK, 1)
                    with suppress(OSError):
                        os.close(lock_fd)
                    with suppress(OSError):
                        lock_path.unlink(missing_ok=True)
                elif os_locked:
                    import fcntl

                    with suppress(OSError):
                        lock_path.unlink(missing_ok=True)
                    with suppress(OSError):
                        fcntl.flock(lock_fd, fcntl.LOCK_UN)
                    with suppress(OSError):
                        os.close(lock_fd)
                else:
                    with suppress(OSError):
                        os.close(lock_fd)
            thread_lock.release()

    # Compatibility alias for existing callers.
    _acquire_claim_lock = claim_lock

    def _move_package(self, source: Path, target_status: str, payload: dict[str, Any]) -> dict[str, Any]:
        target = self.directory(target_status) / source.name
        _write_json(target, payload)
        source.unlink()
        return {**payload, "package_path": str(target.resolve())}

    def _has_unready_failed_package(self, run_id: str) -> bool:
        for source in sorted(self.directory("failed").glob("*.json")):
            try:
                payload = _read_json(source)
            except ImageTaskInboxError:
                continue
            if str(payload.get("run_id") or "").strip() == run_id and not _is_failed_package_media_ready(payload):
                return True
        return False

    def _claimed_package(self, package_id: str) -> tuple[dict[str, Any], Path]:
        safe_id = _package_id(package_id)
        source = self.directory("in_progress") / f"{safe_id}.json"
        if not source.is_file():
            raise ImageTaskInboxError(f"In-progress package is missing: {safe_id}")
        payload = _read_json(source)
        assignment = payload.get("assignment") or {}
        if (
            assignment.get("executor") != "ozon-product-media-generator"
            or assignment.get("execution_mode") != "single_thread"
        ):
            raise ImageTaskInboxError(
                f"Package {safe_id} is not owned by the dedicated single-thread skill."
            )
        return payload, source

    @staticmethod
    def _require_phase(payload: dict[str, Any], package_id: str, *allowed: str) -> None:
        phase = str((payload.get("assignment") or {}).get("phase") or "")
        if phase not in allowed:
            raise ImageTaskInboxError(
                f"Package {package_id} phase {phase!r} is not allowed for this action; "
                f"expected one of {', '.join(allowed)}."
            )


def _thread_lock_for(lock_path: Path) -> threading.Lock:
    with _THREAD_LOCKS_GUARD:
        return _THREAD_LOCKS.setdefault(lock_path, threading.Lock())


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ImageTaskInboxError(f"Invalid image task package: {path}") from exc
    if not isinstance(payload, dict):
        raise ImageTaskInboxError(f"Invalid image task package object: {path}")
    return payload


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    temp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temp.replace(path)


def _normalize_sha256(value: Any, label: str) -> str:
    digest = str(value or "").strip()
    if not _SHA256_RE.fullmatch(digest):
        raise ImageTaskInboxError(f"{label} must be a SHA-256 digest.")
    return digest.lower()


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalize_manifest(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or not raw:
        raise ImageTaskInboxError("Staged media manifest must be a non-empty JSON object.")
    try:
        normalized = deepcopy(raw)
        json.dumps(normalized, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise ImageTaskInboxError("Staged media manifest must be JSON-serializable.") from exc
    if "schema_version" in normalized and normalized["schema_version"] != 1:
        raise ImageTaskInboxError("Staged media manifest schema_version must be 1.")
    if normalized.get("media_revision_sha256") is not None:
        normalized["media_revision_sha256"] = _normalize_sha256(
            normalized["media_revision_sha256"], "Staged media manifest media_revision_sha256"
        )
    if normalized.get("slot_order") is not None and normalized["slot_order"] != list(_CANONICAL_SLOT_IDS):
        raise ImageTaskInboxError("Staged media manifest slot_order must match canonical eight slots.")
    if normalized.get("images") is not None:
        if not isinstance(normalized["images"], list) or len(normalized["images"]) != 8:
            raise ImageTaskInboxError("Staged media manifest images must be a list of eight entries.")
        for item in normalized["images"]:
            if not isinstance(item, dict):
                raise ImageTaskInboxError("Staged media manifest image entries must be JSON objects.")
            for img_sha in ("sha256", "decoded_sha256"):
                if item.get(img_sha) is not None:
                    item[img_sha] = _normalize_sha256(item[img_sha], f"Staged media manifest image {img_sha}")
    for media_key in ("video", "video_cover"):
        media_obj = normalized.get(media_key)
        if isinstance(media_obj, dict) and media_obj.get("sha256") is not None:
            media_obj["sha256"] = _normalize_sha256(
                media_obj["sha256"], f"Staged media manifest {media_key}.sha256"
            )
    grid_obj = normalized.get("grid_checkpoint")
    if isinstance(grid_obj, dict):
        for sha_key in ("raw_grid_sha256", "white_anchor_sha256"):
            if grid_obj.get(sha_key) is not None:
                grid_obj[sha_key] = _normalize_sha256(
                    grid_obj[sha_key], f"Staged media manifest grid_checkpoint.{sha_key}"
                )
    return normalized


def _normalize_generated_media(generated_media: Any, *, require_video: bool) -> dict[str, Any]:
    if not isinstance(generated_media, dict):
        raise ImageTaskInboxError("Product media staging requires a media mapping.")
    images = generated_media.get("images")
    if not isinstance(images, list) or len(images) != 8:
        raise ImageTaskInboxError("Product media staging requires exactly eight validated images.")
    slot_ids: set[str] = set()
    normalized_images: list[dict[str, str]] = []
    for item in images:
        if not isinstance(item, dict):
            raise ImageTaskInboxError("Each staged product image must be a slot/path object.")
        slot_id = str(item.get("slot_id") or "").strip()
        path = str(item.get("path") or "").strip()
        if not slot_id or not path or slot_id in slot_ids:
            raise ImageTaskInboxError("Staged product images require eight unique slot IDs and paths.")
        slot_ids.add(slot_id)
        entry: dict[str, str] = {"slot_id": slot_id, "path": path}
        if item.get("sha256") is not None:
            entry["sha256"] = _normalize_sha256(item["sha256"], f"Staged product image {slot_id} sha256")
        normalized_images.append(entry)
    video = str(generated_media.get("video") or "").strip()
    video_cover = str(generated_media.get("video_cover") or "").strip()
    if require_video and (not video or not video_cover):
        raise ImageTaskInboxError("Product media staging requires a slideshow video and video cover.")
    result: dict[str, Any] = {"images": normalized_images, "video": video, "video_cover": video_cover}
    if generated_media.get("manifest") is not None:
        result["manifest"] = _normalize_manifest(generated_media["manifest"])
    return result


def _has_complete_staged_media(payload: dict[str, Any]) -> bool:
    try:
        _normalize_generated_media(payload.get("generated_media"), require_video=True)
    except ImageTaskInboxError:
        return False
    return True


def _is_failed_package_media_ready(payload: dict[str, Any]) -> bool:
    return (
        str((payload.get("assignment") or {}).get("phase") or "") == "upload_only"
        and str(payload.get("resume_mode") or "") == "upload_only"
        and _has_complete_staged_media(payload)
        and not _awaiting_explicit_approval(payload)
    )


def _staged_slot_digests(generated_media: Any) -> dict[str, str] | None:
    """Return {slot_id: sha256} for all 8 staged images, None if unhashed, or {} on drift."""
    if not isinstance(generated_media, dict):
        return None
    images = generated_media.get("images")
    if not isinstance(images, list) or len(images) != 8:
        return None
    manifest = generated_media.get("manifest")
    manifest_digests = {
        str(entry.get("slot_id") or "").strip(): str(entry.get("sha256") or "").strip().lower()
        for entry in (manifest.get("images") if isinstance(manifest, dict) and isinstance(manifest.get("images"), list) else ())
        if isinstance(entry, dict)
        and str(entry.get("slot_id") or "").strip()
        and _SHA256_RE.fullmatch(str(entry.get("sha256") or "").strip())
    }
    resolved: dict[str, str] = {}
    for entry in images:
        if not isinstance(entry, dict):
            return None
        slot_id = str(entry.get("slot_id") or "").strip()
        raw_path = str(entry.get("path") or "").strip()
        if not slot_id or not raw_path:
            return None
        raw_sha = str(entry.get("sha256") or "").strip()
        declared = raw_sha.lower() if _SHA256_RE.fullmatch(raw_sha) else ""
        manifest_sha = manifest_digests.get(slot_id, "")
        if declared and manifest_sha and declared != manifest_sha:
            return {}
        expected = declared or manifest_sha
        candidate = Path(raw_path)
        if candidate.is_file():
            disk_sha = _file_sha256(candidate).lower()
            if expected and disk_sha != expected:
                return {}
            resolved[slot_id] = disk_sha
        elif expected:
            resolved[slot_id] = expected
    return resolved if len(resolved) == 8 else None


def _validate_repair_contract(payload: dict[str, Any], package_id: str) -> None:
    repair_request = payload.get("repair_request")
    if repair_request is None:
        return
    if not isinstance(repair_request, dict):
        raise ImageTaskInboxError(f"Package {package_id} repair_request must be a JSON object.")
    slot_set: set[str] = set()
    raw_slots = repair_request.get("slot_ids")
    if raw_slots is not None:
        if not isinstance(raw_slots, list) or not raw_slots:
            raise ImageTaskInboxError(f"Package {package_id} repair_request.slot_ids must be a non-empty list.")
        for entry in raw_slots:
            slot_id = entry.strip() if isinstance(entry, str) else ""
            if slot_id not in _CANONICAL_SLOT_SET or slot_id in slot_set:
                raise ImageTaskInboxError(
                    f"Package {package_id} repair_request.slot_ids must contain unique canonical slot IDs."
                )
            slot_set.add(slot_id)
    raw_frozen = repair_request.get("frozen_sha256")
    if raw_frozen is not None:
        if not isinstance(raw_frozen, dict):
            raise ImageTaskInboxError(
                f"Package {package_id} repair_request.frozen_sha256 must be a slot digest mapping."
            )
        if not raw_frozen and not slot_set:
            raise ImageTaskInboxError(
                f"Package {package_id} repair_request.frozen_sha256 mapping must not be empty."
            )
        for key, value in raw_frozen.items():
            slot_key = key.strip() if isinstance(key, str) else ""
            if slot_key not in _FROZEN_ALLOWED_KEYS or not isinstance(value, str) or not _SHA256_RE.fullmatch(value.strip()):
                raise ImageTaskInboxError(
                    f"Package {package_id} repair_request.frozen_sha256 entries must map slot IDs to SHA-256 digests."
                )
            if slot_key in slot_set:
                raise ImageTaskInboxError(
                    f"Package {package_id} repair_request.slot_ids overlaps frozen_sha256 at {slot_key}."
                )


def _validate_repair_staging(payload: dict[str, Any], normalized_media: dict[str, Any]) -> None:
    repair_request = payload.get("repair_request")
    if not isinstance(repair_request, dict):
        return
    staged_slots = {item["slot_id"] for item in normalized_media.get("images") or []}
    raw_slots = repair_request.get("slot_ids")
    repair_slot_set = {str(s).strip() for s in raw_slots} if isinstance(raw_slots, list) else set()
    missing = [s for s in (raw_slots or ()) if str(s).strip() not in staged_slots]
    if missing:
        raise ImageTaskInboxError(
            f"Staged repaired media is missing requested repair slot(s): {', '.join(missing)}."
        )
    frozen = repair_request.get("frozen_sha256")
    if not isinstance(frozen, dict):
        return
    slot_digests = _staged_slot_digests(normalized_media) or {}
    grid_checkpoint = payload.get("grid_checkpoint") or {}
    for raw_key, raw_expected in frozen.items():
        key = str(raw_key).strip()
        expected_sha = str(raw_expected).strip().lower()
        if key in repair_slot_set:
            continue
        if key in {"white_anchor", "raw_grid"}:
            cp_field = "white_anchor_sha256" if key == "white_anchor" else "raw_grid_sha256"
            cp_sha = str(grid_checkpoint.get(cp_field) or "").strip().lower() if isinstance(grid_checkpoint, dict) else ""
            if cp_sha and cp_sha != expected_sha:
                raise ImageTaskInboxError(f"Frozen {key} SHA-256 mismatch during repair staging.")
            continue
        if key not in staged_slots:
            raise ImageTaskInboxError(f"Staged repaired media is missing frozen slot {key}.")
        if slot_digests.get(key) != expected_sha:
            raise ImageTaskInboxError(f"Frozen slot {key} SHA-256 mismatch during repair staging.")


def _repair_requires_explicit_approval(payload: dict[str, Any]) -> bool:
    repair_request = payload.get("repair_request")
    if isinstance(repair_request, dict) and repair_request.get("require_explicit_approval") is True:
        return True
    repaired_approval = payload.get("repaired_media_approval")
    return isinstance(repaired_approval, dict) and (
        repaired_approval.get("required") is True
        or str(repaired_approval.get("status") or "").strip().casefold() == "awaiting_approval"
    )


def _approval_matches_current_media(
    payload: dict[str, Any],
    record: dict[str, Any],
    *,
    require_slot_hashes: bool,
) -> bool:
    approved_at = str(record.get("approved_at") or "").strip()
    media_ready_at = str(payload.get("media_ready_at") or "").strip()
    if not approved_at or (media_ready_at and approved_at < media_ready_at):
        return False
    expected_revision = int(payload.get("media_revision") or 1)
    raw_revision = record.get("media_revision")
    if payload.get("media_revision") is not None or raw_revision is not None:
        try:
            if raw_revision is None or int(raw_revision) != expected_revision:
                return False
        except (TypeError, ValueError):
            return False
    current_digests = _staged_slot_digests(payload.get("generated_media"))
    if current_digests == {}:
        return False
    raw_slot_hashes = record.get("slot_sha256")
    if raw_slot_hashes is None:
        return not (require_slot_hashes and current_digests is not None)
    if not isinstance(raw_slot_hashes, dict) or not current_digests:
        return False
    return set(raw_slot_hashes) == set(current_digests) and all(
        str(raw_slot_hashes.get(slot_id) or "").strip().lower() == digest
        for slot_id, digest in current_digests.items()
    )


def _is_explicitly_approved(payload: dict[str, Any]) -> bool:
    repaired_approval = payload.get("repaired_media_approval")
    if (
        isinstance(repaired_approval, dict)
        and repaired_approval.get("approved") is True
        and str(repaired_approval.get("status") or "").strip().casefold() == "approved"
        and _approval_matches_current_media(payload, repaired_approval, require_slot_hashes=False)
    ):
        return True
    review_approval = payload.get("review_approval")
    return (
        isinstance(review_approval, dict)
        and str(review_approval.get("status") or "").strip().casefold() == "approved"
        and _approval_matches_current_media(payload, review_approval, require_slot_hashes=True)
    )


def _awaiting_explicit_approval(payload: dict[str, Any]) -> bool:
    return _repair_requires_explicit_approval(payload) and not _is_explicitly_approved(payload)


def _validate_package_contract(payload: dict[str, Any], package_id: str) -> None:
    schema_version = payload.get("schema_version")
    if schema_version not in {2, 3}:
        raise ImageTaskInboxError(f"Package {package_id} must use image task schema_version=2 or 3.")
    if payload.get("kind") != "ozon_product_image_generation_and_upload":
        raise ImageTaskInboxError(f"Package {package_id} has an unsupported kind.")
    if not str(payload.get("run_id") or "").strip():
        raise ImageTaskInboxError(f"Package {package_id} has no run_id.")
    if not str(payload.get("seed_id") or "").strip():
        raise ImageTaskInboxError(f"Package {package_id} has no seed_id.")
    target = payload.get("store_target")
    if not isinstance(target, dict):
        raise ImageTaskInboxError(f"Package {package_id} has no store target.")
    try:
        import_task_id = int(target.get("seller_import_task_id"))
    except (TypeError, ValueError):
        import_task_id = 0
    if import_task_id <= 0:
        raise ImageTaskInboxError(f"Package {package_id} requires a positive seller_import_task_id.")
    try:
        product_id = int(target.get("product_id") or 0)
    except (TypeError, ValueError):
        product_id = 0
    binding_state = str(target.get("binding_state") or "").strip()
    if product_id <= 0 and not (schema_version == 3 and binding_state == "awaiting_ozon_product"):
        raise ImageTaskInboxError(f"Package {package_id} requires a positive product_id.")
    if product_id > 0 and schema_version == 3 and binding_state != "bound":
        raise ImageTaskInboxError(
            f"Package {package_id} with a product_id must have binding_state='bound'."
        )
    contract = payload.get("generation_contract")
    if not isinstance(contract, dict):
        raise ImageTaskInboxError(f"Package {package_id} has no generation contract.")
    for field, expected in {
        "generation_mode": "single_thread_8_grid",
        "grid_layout": "4x2",
        "public_media": "auto_quick_tunnel",
    }.items():
        if contract.get(field) != expected:
            raise ImageTaskInboxError(
                f"Package {package_id} generation_contract.{field} must be {expected!r}."
            )
    identity = contract.get("identity_reference")
    if not isinstance(identity, dict):
        raise ImageTaskInboxError(f"Package {package_id} has no identity-reference contract.")
    for field, expected in {
        "required": True,
        "source": "generated_white_anchor",
        "reference_index": 1,
        "reference_count": 1,
        "additional_image_references_allowed": False,
        "reuse_for_all_finished_calls": True,
        "reuse_for_repairs": True,
        "product_identity_source": "white_anchor_only",
        "composition_source": "fixed_skill_prompt_only",
    }.items():
        if identity.get(field) != expected:
            raise ImageTaskInboxError(
                f"Package {package_id} identity_reference.{field} must be {expected!r}."
            )
    evidence = payload.get("evidence")
    if isinstance(evidence, dict) and evidence.get("ozon_reference_images"):
        raise ImageTaskInboxError(
            f"Package {package_id} must not send Ozon images to generation."
        )
    _validate_repair_contract(payload, package_id)


def _package_id(value: str) -> str:
    text = str(value or "").strip()
    if not text or not re.fullmatch(r"[A-Za-z0-9._-]+", text):
        raise ImageTaskInboxError("Invalid image task package ID.")
    return text


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()
