from __future__ import annotations

import argparse
from collections.abc import Callable
import json
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ozon_v2.adapters.fs_repo import FsRepo  # noqa: E402
from ozon_v2.adapters.public_media import (  # noqa: E402
    CloudflareQuickTunnelMediaPublisher,
    PublicMediaError,
    stop_quick_tunnel_gateway,
)
from ozon_v2.adapters.seller_api import SellerApiAdapter, SellerApiError, validate_video_template_fields  # noqa: E402
from ozon_v2.app.context import build_default_context  # noqa: E402
from ozon_v2.images.cdn_identity import is_allowed_cdn_url, verify_cdn_gallery  # noqa: E402
from ozon_v2.images.media_integrity import (  # noqa: E402
    APPROVED_SLOT_IDS,
    is_exact_three_by_two_image as _is_exact_three_by_two_image,
    is_valid_identity_anchor as _is_valid_identity_anchor,
    reconcile_upload_progress,
    sha256_file as _sha256,
    validate_ordered_gallery_images,
    verify_media_readback,
    verify_staged_media_package,
)
from ozon_v2.images.slideshow import SlideshowError, build_product_slideshow  # noqa: E402
from ozon_v2.images.task_inbox import ImageTaskInbox, ImageTaskInboxError  # noqa: E402
from ozon_v2.services.workbench_service import WorkbenchService  # noqa: E402


def _print(payload: Any) -> None:
    rendered = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    try:
        print(rendered)
    except UnicodeEncodeError:
        print(json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Single-thread inbox for post-product Ozon image generation and upload tasks"
    )
    parser.add_argument("--runtime-root", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    commands.add_parser("media-start")
    commands.add_parser("media-stop")

    claim = commands.add_parser("claim-next")
    claim.add_argument("--run-id")

    stage = commands.add_parser("stage-grid")
    stage.add_argument("--package", required=True)
    stage.add_argument("--grid", required=True)
    stage.add_argument("--white-anchor", required=True)

    slideshow = commands.add_parser("build-slideshow")
    slideshow.add_argument("--package", required=True)
    slideshow.add_argument("--output-dir", required=True)
    slideshow.add_argument(
        "--image",
        action="append",
        required=True,
        help=(
            "Ordered slot_id=absolute_path entry; provide exactly eight in fixed order: "
            + ", ".join(APPROVED_SLOT_IDS)
        ),
    )

    stage_media = commands.add_parser("stage-media")
    stage_media.add_argument("--package", required=True)
    stage_media.add_argument(
        "--image",
        action="append",
        required=True,
        help=(
            "Ordered slot_id=absolute_path entry; provide exactly eight in fixed order: "
            + ", ".join(APPROVED_SLOT_IDS)
        ),
    )
    stage_media.add_argument("--video", required=True)
    stage_media.add_argument("--video-cover", required=True)

    upload = commands.add_parser("upload-gallery")
    upload.add_argument("--package", required=True)
    upload.add_argument("--product-id", type=int)
    upload.add_argument(
        "--image",
        action="append",
        help=(
            "Ordered slot_id=absolute_path entry; provide exactly eight in fixed order: "
            + ", ".join(APPROVED_SLOT_IDS)
        ),
    )
    upload.add_argument("--video")
    upload.add_argument("--video-cover")

    fail = commands.add_parser("fail")
    fail.add_argument("--package", required=True)
    fail.add_argument("--reason", required=True)

    release = commands.add_parser("release")
    release.add_argument("--package", required=True)
    release.add_argument("--reason", required=True)
    resume = commands.add_parser("resume-failed")
    resume.add_argument("--package", required=True)
    resume.add_argument("--authorization", required=True)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    runtime_root = Path(args.runtime_root).resolve()
    inbox = ImageTaskInbox(runtime_root)
    context = build_default_context(runtime_root=runtime_root)
    repo = FsRepo(context)
    publisher = CloudflareQuickTunnelMediaPublisher(runtime_root)
    if args.command == "status":
        _print(inbox.status())
        return 0
    if args.command == "media-start":
        _print(publisher.preflight())
        return 0
    if args.command == "media-stop":
        _print(stop_quick_tunnel_gateway(runtime_root))
        return 0
    if args.command == "claim-next":
        if args.run_id is not None:
            run_id = str(args.run_id).strip()
            if not run_id:
                raise ImageTaskInboxError("claim-next --run-id must be non-empty.")
            claimed = inbox.claim_next(run_id=run_id)
        else:
            claimed = inbox.claim_next()
        _print(claimed or {"status": "idle"})
        return 0
    if args.command == "fail":
        _print(inbox.fail(args.package, args.reason))
        return 0
    if args.command == "release":
        _print(inbox.release(args.package, args.reason))
        return 0
    if args.command == "resume-failed":
        _print(inbox.resume_failed(args.package, args.authorization))
        return 0
    if args.command == "stage-grid":
        package = inbox.load_in_progress(args.package)
        phase = str((package.get("assignment") or {}).get("phase") or "")
        if phase != "grid_generation":
            raise ImageTaskInboxError(
                f"Package {args.package} is not assigned for grid generation."
            )
        grid_path = _media_path(args.grid, (".jpg", ".jpeg", ".png", ".webp"), "4x2 grid")
        anchor_path = _media_path(
            args.white_anchor,
            (".jpg", ".jpeg", ".png", ".webp"),
            "white identity anchor",
        )
        if not _is_exact_three_by_two_image(grid_path):
            raise ImageTaskInboxError(f"Raw 4x2 grid is not exact 3:2: {grid_path}")
        if not _is_valid_identity_anchor(anchor_path):
            raise ImageTaskInboxError(
                f"White identity anchor must be a readable image at least 320 pixels on each side: {anchor_path}"
            )
        staged = inbox.stage_grid(
            args.package,
            {
                "raw_grid_path": str(grid_path),
                "raw_grid_sha256": _sha256(grid_path),
                "white_anchor_path": str(anchor_path),
                "white_anchor_sha256": _sha256(anchor_path),
            },
        )
        _print(staged)
        return 0

    package = inbox.load_in_progress(args.package)
    phase = str((package.get("assignment") or {}).get("phase") or "")
    if args.command in {"build-slideshow", "stage-media"} and phase != "grid_crop":
        raise ImageTaskInboxError(
            f"Package {args.package} is not assigned for product media completion."
        )
    if args.command == "upload-gallery" and phase != "upload_only":
        raise ImageTaskInboxError(
            f"Package {args.package} cannot upload before the batch media barrier."
        )
    if args.command == "upload-gallery" and not args.image:
        generated_media = package.get("generated_media") or {}
        args.image = [
            f"{item.get('slot_id')}={item.get('path')}"
            for item in generated_media.get("images") or []
            if isinstance(item, dict)
        ]
        args.video = args.video or generated_media.get("video")
        args.video_cover = args.video_cover or generated_media.get("video_cover")

    if args.command == "build-slideshow":
        source_files = _ordered_source_files(args.image)
        result = build_product_slideshow(
            [item["path"] for item in source_files],
            output_dir=Path(args.output_dir).resolve(),
        )
        _print(result)
        return 0

    video_path = _media_path(args.video, ".mp4", "slideshow video")
    cover_path = _media_path(
        args.video_cover,
        (".jpg", ".jpeg"),
        "slideshow video cover",
    )

    verified = verify_staged_media_package(
        package,
        image_entries=args.image or [],
        video_path=video_path,
        cover_path=cover_path,
        require_grid_checkpoint=(args.command == "stage-media"),
        verify_existing_manifest=(args.command == "upload-gallery"),
    )
    source_files = verified["source_files"]
    manifest = verified["manifest"]

    if args.command == "stage-media":
        staged = inbox.stage_media(
            args.package,
            {
                "images": source_files,
                "video": str(video_path),
                "video_cover": str(cover_path),
                "manifest": manifest,
            },
        )
        staged = _ensure_manifest_persisted(staged, manifest)
        _print(staged)
        return 0

    seller_api = _seller_for_media_package(package, repo)
    try:
        product_id = _resolve_product_id(package, seller_api)
    except SellerApiError:
        waiting_payload: dict[str, Any] = {
            "images": source_files,
            "video": str(video_path),
            "video_cover": str(cover_path),
        }
        if verified["has_stored_manifest"]:
            waiting_payload["manifest"] = manifest
        waiting = inbox.await_product(args.package, waiting_payload)
        _print(waiting)
        return 0
    if args.product_id is not None and args.product_id != product_id:
        raise ImageTaskInboxError("Requested product ID does not match the verified image task package.")
    target = package.get("store_target") or {}
    validate_video_template_fields(target.get("video_template_fields") or [])
    progress, readback_context = reconcile_upload_progress(
        package,
        product_id=product_id,
        verified_media=verified,
    )
    if "before_media" not in progress:
        progress["before_media"] = seller_api.get_product_media_readback(product_id)
        inbox.record_upload_progress(args.package, progress)
    publication = progress.get("public_media") or publisher.publish_product(
        run_id=str(package["run_id"]),
        seed_id=str(package["seed_id"]),
        source_files=[
            *source_files,
            {"slot_id": "slideshow_video", "path": str(video_path)},
            {"slot_id": "video_cover", "path": str(cover_path)},
        ],
    )
    progress["public_media"] = publication
    inbox.record_upload_progress(args.package, progress)
    public_by_slot = {
        str(item["slot_id"]): str(item["public_url"])
        for item in publication["items"]
    }
    gallery_urls = [
        public_by_slot[str(item["slot_id"])]
        for item in source_files
    ]
    picture_result = progress.get("ozon_picture_import") or seller_api.replace_product_pictures(
        product_id=product_id,
        images=gallery_urls,
    )
    progress["ozon_picture_import"] = picture_result
    inbox.record_upload_progress(args.package, progress)
    video_result = progress.get("ozon_video_import") or seller_api.attach_product_video_assets(
        seller_api_item=target.get("seller_api_item") or {},
        video_url=public_by_slot["slideshow_video"],
        video_cover_url=public_by_slot["video_cover"],
        video_template_fields=target.get("video_template_fields") or [],
        image_urls=gallery_urls,
    )
    progress["ozon_video_import"] = video_result
    inbox.record_upload_progress(args.package, progress)
    task = seller_api.get_product_import_info(int(video_result["task_id"]))
    readback = seller_api.get_product_media_readback(product_id)
    verification = _verify_upload_readback_with_cdn_fallback(
        product_id=product_id,
        offer_id=str(target.get("offer_id") or ""),
        task=task,
        readback=readback,
        before=progress["before_media"],
        gallery_urls=gallery_urls,
        source_files=source_files,
        video_url=public_by_slot["slideshow_video"],
        video_cover_url=public_by_slot["video_cover"],
        video_template_fields=target.get("video_template_fields") or [],
        picture_import=picture_result if isinstance(picture_result, dict) else None,
        expected_slot_ids=APPROVED_SLOT_IDS,
        unchanged_slots=readback_context["unchanged_slots"],
        changed_slots=readback_context["changed_slots"],
        previous_verified_gallery=readback_context["previous_verified_gallery"],
    )
    progress.update(
        ozon_video_task_readback=task,
        media_readback=readback,
        media_verification=verification,
    )
    inbox.record_upload_progress(args.package, progress)
    if not verification["confirmed"]:
        _print(
            {
                "status": "awaiting_media_confirmation",
                "package_id": args.package,
                "product_id": product_id,
                "verification": verification,
                "message": (
                    "Keep media gateway running. Rerun upload-gallery for this package "
                    "to read status; saved submissions are reused."
                ),
            }
        )
        return 0
    completed = inbox.complete(
        args.package,
        progress,
    )
    _print(completed)
    return 0


def _ensure_manifest_persisted(staged: Any, manifest: dict[str, Any]) -> Any:
    """Persist generated_media['manifest'] if an older ImageTaskInbox.stage_media omitted it."""
    if not isinstance(staged, dict):
        return staged
    generated = staged.get("generated_media")
    if isinstance(generated, dict) and generated.get("manifest") == manifest:
        return staged
    raw_path = staged.get("package_path")
    if not isinstance(raw_path, (str, Path)) or not str(raw_path).strip():
        return staged
    package_path = Path(raw_path)
    if not package_path.is_file():
        return staged
    try:
        persisted = json.loads(package_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return staged
    if not isinstance(persisted, dict) or not isinstance(persisted.get("generated_media"), dict):
        return staged
    persisted["generated_media"]["manifest"] = manifest
    temp = package_path.with_suffix(package_path.suffix + ".tmp")
    temp.write_text(
        json.dumps(persisted, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temp.replace(package_path)
    return {**persisted, "package_path": str(package_path.resolve())}


def _seller_for_media_package(package: dict[str, Any], repo: FsRepo) -> SellerApiAdapter:
    run_id = str(package.get("run_id") or "").strip()
    if not run_id:
        raise ImageTaskInboxError("Media package has no batch ID.")
    try:
        client_id = WorkbenchService(repo=repo)._bound_upload_client(run_id)
    except FileNotFoundError as exc:
        raise ImageTaskInboxError("Media package has no matching historical batch.") from exc
    declared = (package.get("store_target") or {}).get("seller_client_id")
    if declared is not None and str(declared).strip() != client_id:
        raise ImageTaskInboxError("Media package and product batch belong to different stores.")
    return SellerApiAdapter(repo, expected_client_id=client_id)


def _picture_receipt_matches_submitted_gallery(
    picture_import: dict[str, Any] | None,
    slot_verifications: list[dict[str, Any]],
) -> bool:
    if not isinstance(picture_import, dict) or picture_import.get("errors") or not slot_verifications:
        return False
    pictures = picture_import.get("pictures")
    if not isinstance(pictures, list) or len(pictures) != len(slot_verifications):
        return False
    for slot in slot_verifications:
        if not isinstance(slot, dict):
            return False
        corroborated = slot.get("corroborated_url")
        if not corroborated:
            return False
        if corroborated == slot.get("submitted_url"):
            continue
        if slot.get("confirmed") and corroborated == slot.get("actual_url"):
            continue
        return False
    return True


def _verify_upload_readback_with_cdn_fallback(
    *,
    product_id: int,
    offer_id: str,
    task: dict[str, Any],
    readback: dict[str, Any],
    before: dict[str, Any],
    gallery_urls: list[str],
    source_files: list[dict[str, Any]],
    video_url: str,
    video_template_fields: list[dict[str, Any]],
    video_cover_url: str | None = None,
    picture_import: dict[str, Any] | None = None,
    expected_slot_ids: list[str] | tuple[str, ...] | None = None,
    unchanged_slots: set[str] | list[str] | tuple[str, ...] | None = None,
    changed_slots: set[str] | list[str] | tuple[str, ...] | None = None,
    previous_verified_gallery: list[str] | dict[str, str] | None = None,
    cdn_gallery_verifier: Callable[..., list[bool]] | None = None,
) -> dict[str, Any]:
    common_kwargs: dict[str, Any] = {
        "product_id": product_id,
        "offer_id": offer_id,
        "task": task,
        "readback": readback,
        "before": before,
        "gallery_urls": gallery_urls,
        "video_url": video_url,
        "video_template_fields": video_template_fields,
        "video_cover_url": video_cover_url,
        "picture_import": picture_import,
        "expected_slot_ids": expected_slot_ids,
        "unchanged_slots": unchanged_slots,
        "changed_slots": changed_slots,
        "previous_verified_gallery": previous_verified_gallery,
    }
    verification = _verify_media_readback(**common_kwargs)
    if (
        verification.get("confirmed")
        or verification.get("gallery_confirmed")
        or not verification.get("import_task_confirmed")
        or not verification.get("video_fields_confirmed")
        or verification.get("cover_image_field_confirmed") is False
        or verification.get("gallery_match_mode") != "uncertain_staged_cdn"
    ):
        return verification

    slot_verifications = verification.get("gallery_slot_verifications") or []
    if not _picture_receipt_matches_submitted_gallery(picture_import, slot_verifications):
        return verification

    uncertain_entries = [
        slot
        for slot in slot_verifications
        if isinstance(slot, dict) and slot.get("status") == "uncertain_staged_cdn"
    ]
    if not uncertain_entries or not all(
        is_allowed_cdn_url(str(slot.get("actual_url") or ""))
        for slot in uncertain_entries
    ):
        return verification

    source_path_by_slot = {
        str(item["slot_id"]): str(item["path"])
        for item in source_files
        if isinstance(item, dict) and item.get("slot_id") and item.get("path")
    }
    if any(str(slot.get("slot_id") or "") not in source_path_by_slot for slot in slot_verifications):
        return verification

    all_source_paths = [
        source_path_by_slot[str(slot["slot_id"])]
        for slot in slot_verifications
    ]
    unmatched_urls = [str(slot["actual_url"]) for slot in uncertain_entries]
    unmatched_source_paths = [
        source_path_by_slot[str(slot["slot_id"])]
        for slot in uncertain_entries
    ]
    verifier = cdn_gallery_verifier or verify_cdn_gallery
    matches = verifier(
        unmatched_urls,
        unmatched_source_paths,
        reference_paths=all_source_paths,
    )
    if not isinstance(matches, list) or len(matches) != len(uncertain_entries):
        return verification

    corroborated_slot_urls = {
        str(slot["slot_id"]): str(slot["actual_url"])
        for slot, matched in zip(uncertain_entries, matches, strict=True)
        if matched is True
    }
    if not corroborated_slot_urls:
        return verification
    return _verify_media_readback(
        **common_kwargs,
        corroborated_slot_urls=corroborated_slot_urls,
    )


def _verify_media_readback(
    *,
    product_id: int,
    offer_id: str,
    task: dict[str, Any],
    readback: dict[str, Any],
    before: dict[str, Any],
    gallery_urls: list[str],
    video_url: str,
    video_template_fields: list[dict[str, Any]],
    video_cover_url: str | None = None,
    picture_import: dict[str, Any] | None = None,
    expected_slot_ids: list[str] | tuple[str, ...] | None = None,
    unchanged_slots: set[str] | list[str] | tuple[str, ...] | None = None,
    changed_slots: set[str] | list[str] | tuple[str, ...] | None = None,
    previous_verified_gallery: list[str] | dict[str, str] | None = None,
    corroborated_slot_urls: list[str] | dict[str, str] | None = None,
) -> dict[str, Any]:
    return verify_media_readback(
        product_id=product_id,
        offer_id=offer_id,
        task=task,
        readback=readback,
        before=before,
        gallery_urls=gallery_urls,
        video_url=video_url,
        video_template_fields=video_template_fields,
        video_cover_url=video_cover_url,
        picture_import=picture_import,
        expected_slot_ids=expected_slot_ids,
        unchanged_slots=unchanged_slots,
        changed_slots=changed_slots,
        previous_verified_gallery=previous_verified_gallery,
        corroborated_slot_urls=corroborated_slot_urls,
    )


def _ordered_source_files(values: list[str]) -> list[dict[str, Any]]:
    records = validate_ordered_gallery_images(values)
    return [{"slot_id": item["slot_id"], "path": item["path"]} for item in records]


def _media_path(
    value: str,
    suffixes: str | tuple[str, ...],
    label: str,
) -> Path:
    path = Path(str(value or "")).resolve()
    accepted = (suffixes,) if isinstance(suffixes, str) else suffixes
    if not path.is_file() or path.suffix.casefold() not in accepted:
        raise ImageTaskInboxError(f"Invalid {label}: {path}")
    return path


def _resolve_product_id(
    package: dict[str, Any],
    seller_api: SellerApiAdapter,
) -> int:
    target = package.get("store_target") or {}
    stored_product_id = target.get("product_id")
    if stored_product_id:
        return int(stored_product_id)
    offer_id = str(target.get("offer_id") or "").strip()
    lookup = getattr(seller_api, "get_product_state_by_offer_id", None)
    if offer_id and callable(lookup):
        product_state = lookup(offer_id)
        if (
            isinstance(product_state, dict)
            and product_state.get("is_created") is True
            and int(product_state.get("product_id") or 0) > 0
        ):
            return int(product_state["product_id"])
    task_id = target.get("seller_import_task_id")
    if task_id is None:
        raise SellerApiError("Image task package has no Seller import task ID.")
    status = seller_api.get_product_import_info(int(task_id))
    for item in status.get("items") or []:
        if offer_id and str(item.get("offer_id") or "") != offer_id:
            continue
        product_id = item.get("product_id")
        item_status = str(item.get("status") or "").strip().casefold()
        created = item.get("is_created") is True or item_status in {
            "accepted",
            "created",
            "imported",
            "processed",
            "success",
        }
        if product_id and created:
            return int(product_id)
    raise SellerApiError("Ozon product_id is not ready for this image task package.")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (
        ImageTaskInboxError,
        PublicMediaError,
        SellerApiError,
        SlideshowError,
    ) as exc:
        _print({"ok": False, "error": str(exc)})
        raise SystemExit(2)
