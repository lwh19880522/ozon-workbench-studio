"""Readiness and task status shared by upload presentation and orchestration."""
from __future__ import annotations

from typing import Any


def upload_action_state(local_ready: bool, preview: dict | None, submission: dict | None) -> dict[str, Any]:
    preview, submission = preview or {}, submission or {}
    status = str(submission.get("status") or "")
    # Retrying a rejected import remains possible; an accepted/in-flight or
    # otherwise ambiguous submission is never advertised as a new upload.
    rejected = status in {"failed", "error", "declined", "rejected_by_ozon"}
    submitted = bool(submission) and not rejected
    can_preview = local_ready and not submitted
    preview_blocked = preview.get("status") == "blocked"
    retry_preview = (not rejected or preview.get("confirmation_token") != submission.get("confirmation_token")
                     or preview.get("retry_of_submission") == {"task_id": submission.get("task_id"), "submitted_at": submission.get("submitted_at")})
    can_submit = bool(can_preview and retry_preview and not preview_blocked
                      and preview.get("status") == "awaiting_user_confirmation"
                      and preview.get("confirmation_token"))
    if status == "accepted_by_ozon":
        stage = "built"
    elif submitted:
        stage = "submitted"
    elif not local_ready:
        stage = "local_blocked"
    elif preview_blocked:
        stage = "preview_blocked"
    elif can_submit:
        stage = "ready_to_submit"
    elif rejected:
        stage = "submission_failed"
    else:
        stage = "awaiting_preview"
    return {"local_data_ready": local_ready, "can_preview": can_preview,
            "can_submit": can_submit, "upload_stage": stage,
            "ready_to_build": can_preview and not preview_blocked and (not rejected or can_submit)}


def media_status(legacy_status: str, submission: dict | None) -> dict[str, str]:
    submission = submission or {}
    package_id = str(submission.get("image_task_package_id") or "")
    package_status = str(submission.get("image_task_package_status") or "")
    return {"image_generation_status": (package_status or "unknown") if package_id else legacy_status,
            "image_generation_status_source": "image_task_package" if package_id else "legacy_image_job",
            "legacy_image_generation_status": legacy_status}
