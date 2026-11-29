from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from PIL import Image, ImageChops, ImageOps, ImageStat, UnidentifiedImageError

from ozon_v2.images.slideshow import SlideshowError, _ffmpeg_executable
from ozon_v2.images.task_inbox import ImageTaskInboxError


APPROVED_SLOT_IDS: tuple[str, ...] = (
    "main_01",
    "main_02",
    "detail_01",
    "detail_02",
    "detail_03",
    "detail_04",
    "detail_05",
    "detail_06",
)
MANIFEST_SCHEMA_VERSION = 1

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_VIDEO_STREAM_RE = re.compile(
    r"Stream\s+#0:\d+(?:\[[^\]]+\])?(?:\([^)]*\))?:\s+Video:\s+([A-Za-z0-9_.-]+).*?,\s+(\d+)x(\d+)(?:[\s,\[]|$)"
)
_DURATION_RE = re.compile(r"Duration:\s+(\d+):(\d+):(\d+(?:\.\d+)?)")

_VIDEO_THUMB_W = 24
_VIDEO_THUMB_H = 32
_COVER_THUMB_W = 48
_COVER_THUMB_H = 64

_OK_PICTURE_IMPORT_STATES = {"", "uploaded", "imported", "processed", "success", "ready"}


class MediaIntegrityError(ImageTaskInboxError):
    """Raised when media slots, hashes, video/cover provenance, or manifests fail verification."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_sha256(payload: Any) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _normalize_sha256(value: Any, label: str) -> str:
    text = str(value or "").strip()
    if not _SHA256_RE.fullmatch(text):
        raise MediaIntegrityError(f"{label} must be a 64-character SHA-256 hex digest.")
    return text.lower()


def is_valid_identity_anchor(path: Path) -> bool:
    try:
        with Image.open(path) as source:
            source.load()
            normalized = ImageOps.exif_transpose(source)
            return min(normalized.size) >= 320
    except (OSError, ValueError, UnidentifiedImageError):
        return False


def is_exact_three_by_two_image(path: Path) -> bool:
    try:
        with Image.open(path) as image:
            image.load()
            normalized = ImageOps.exif_transpose(image)
            width, height = normalized.size
    except (OSError, ValueError, UnidentifiedImageError):
        return False
    return width > 0 and height > 0 and width * 2 == height * 3


def decode_three_by_four_image(
    path: Path,
    *,
    label: str,
    require_jpeg: bool = False,
) -> dict[str, Any]:
    if not path.is_file():
        raise MediaIntegrityError(f"Missing {label}: {path}")
    try:
        with Image.open(path) as source:
            image_format = (source.format or "").upper()
            source.load()
            normalized = ImageOps.exif_transpose(source).convert("RGB")
            width, height = normalized.size
            pixel_bytes = normalized.tobytes()
    except (OSError, ValueError, UnidentifiedImageError) as exc:
        raise MediaIntegrityError(f"Unreadable or corrupt {label}: {path}") from exc
    if require_jpeg and image_format != "JPEG":
        raise MediaIntegrityError(f"{label} must be a valid JPEG image: {path}")
    if width <= 0 or height <= 0 or width * 4 != height * 3:
        raise MediaIntegrityError(f"{label} is not exact 3:4 ({width}x{height}): {path}")
    decoded_hasher = hashlib.sha256()
    decoded_hasher.update(f"RGB:{width}x{height}:".encode("ascii"))
    decoded_hasher.update(pixel_bytes)
    return {
        "path": str(path),
        "sha256": sha256_file(path),
        "decoded_sha256": decoded_hasher.hexdigest(),
        "width": width,
        "height": height,
        "format": image_format,
    }


def validate_ordered_gallery_images(values: list[str]) -> list[dict[str, Any]]:
    if not isinstance(values, list) or len(values) != len(APPROVED_SLOT_IDS):
        raise MediaIntegrityError(
            "Exactly eight ordered generated images are required: "
            + ", ".join(APPROVED_SLOT_IDS)
            + "."
        )
    records: list[dict[str, Any]] = []
    seen_decoded: dict[str, str] = {}
    for index, value in enumerate(values):
        slot_id, separator, raw_path = str(value).partition("=")
        slot_id = slot_id.strip()
        expected_slot = APPROVED_SLOT_IDS[index]
        if not separator or not slot_id or not raw_path.strip():
            raise MediaIntegrityError(f"Invalid generated image entry: {value}")
        if slot_id != expected_slot:
            raise MediaIntegrityError(
                "Generated gallery images must use exact fixed slot IDs and order "
                f"{list(APPROVED_SLOT_IDS)}; got slot {slot_id!r} at position {index + 1} "
                f"(expected {expected_slot!r})."
            )
        path = Path(raw_path).resolve()
        decoded = decode_three_by_four_image(path, label=f"generated image ({slot_id})")
        decoded_digest = decoded["decoded_sha256"]
        if decoded_digest in seen_decoded:
            raise MediaIntegrityError(
                f"Generated gallery images must have unique decoded content: "
                f"slot {slot_id} duplicates slot {seen_decoded[decoded_digest]}."
            )
        seen_decoded[decoded_digest] = slot_id
        records.append({"slot_id": slot_id, **decoded})
    return records


def verify_grid_checkpoint(
    package: dict[str, Any],
    *,
    required: bool,
) -> dict[str, str] | None:
    checkpoint = package.get("grid_checkpoint")
    if checkpoint is None:
        if required:
            raise MediaIntegrityError(
                "Package is missing grid_checkpoint with frozen 4x2 grid and white anchor hashes."
            )
        return None
    if not isinstance(checkpoint, dict):
        raise MediaIntegrityError("Package grid_checkpoint must be an object.")
    raw_grid_path_str = str(checkpoint.get("raw_grid_path") or "").strip()
    white_anchor_path_str = str(checkpoint.get("white_anchor_path") or "").strip()
    if not raw_grid_path_str or not white_anchor_path_str:
        raise MediaIntegrityError("grid_checkpoint requires raw_grid_path and white_anchor_path.")
    raw_grid_sha256 = _normalize_sha256(checkpoint.get("raw_grid_sha256"), "grid_checkpoint.raw_grid_sha256")
    white_anchor_sha256 = _normalize_sha256(
        checkpoint.get("white_anchor_sha256"), "grid_checkpoint.white_anchor_sha256"
    )

    grid_path = Path(raw_grid_path_str).resolve()
    anchor_path = Path(white_anchor_path_str).resolve()
    if not grid_path.is_file():
        raise MediaIntegrityError(f"Frozen 4x2 grid file is missing: {grid_path}")
    if not anchor_path.is_file():
        raise MediaIntegrityError(f"Frozen white anchor file is missing: {anchor_path}")
    actual_grid_sha = sha256_file(grid_path)
    if actual_grid_sha != raw_grid_sha256:
        raise MediaIntegrityError(
            f"Frozen 4x2 grid hash mismatch for {grid_path}: expected {raw_grid_sha256}, got {actual_grid_sha}."
        )
    if not is_exact_three_by_two_image(grid_path):
        raise MediaIntegrityError(f"Frozen 4x2 grid is no longer a valid exact 3:2 image: {grid_path}")
    actual_anchor_sha = sha256_file(anchor_path)
    if actual_anchor_sha != white_anchor_sha256:
        raise MediaIntegrityError(
            f"Frozen white anchor hash mismatch for {anchor_path}: "
            f"expected {white_anchor_sha256}, got {actual_anchor_sha}."
        )
    if not is_valid_identity_anchor(anchor_path):
        raise MediaIntegrityError(
            f"Frozen white anchor is no longer a valid >=320px readable image: {anchor_path}"
        )
    return {
        "raw_grid_path": str(grid_path),
        "raw_grid_sha256": actual_grid_sha,
        "white_anchor_path": str(anchor_path),
        "white_anchor_sha256": actual_anchor_sha,
    }


def validate_repair_request(
    package: dict[str, Any],
    image_records: list[dict[str, Any]],
    grid_info: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    repair_request = package.get("repair_request")
    if repair_request is None:
        return None
    if not isinstance(repair_request, dict):
        raise MediaIntegrityError("Package repair_request must be an object.")
    raw_frozen = repair_request.get("frozen_sha256")
    if not isinstance(raw_frozen, dict):
        raise MediaIntegrityError("Package repair_request.frozen_sha256 must be a slot-to-sha256 map.")

    by_slot = {item["slot_id"]: item for item in image_records}
    frozen_slot_hashes: dict[str, str] = {}
    for raw_key, raw_hash in raw_frozen.items():
        key = str(raw_key or "").strip()
        expected_hash = _normalize_sha256(raw_hash, f"repair_request.frozen_sha256[{key!r}]")
        if key in APPROVED_SLOT_IDS:
            frozen_slot_hashes[key] = expected_hash
        elif key == "white_anchor":
            if grid_info is None or grid_info["white_anchor_sha256"] != expected_hash:
                raise MediaIntegrityError(
                    "Repair request frozen white_anchor hash does not match verified grid_checkpoint."
                )
        elif key == "raw_grid":
            if grid_info is None or grid_info["raw_grid_sha256"] != expected_hash:
                raise MediaIntegrityError(
                    "Repair request frozen raw_grid hash does not match verified grid_checkpoint."
                )
        else:
            raise MediaIntegrityError(
                f"Unknown slot in repair_request.frozen_sha256: {key!r}."
            )

    # Also enforce optional explicit anchor/grid hashes if recorded directly on repair_request.
    for field, grid_key in (("white_anchor_sha256", "white_anchor_sha256"), ("raw_grid_sha256", "raw_grid_sha256")):
        if repair_request.get(field) is not None:
            expected_extra = _normalize_sha256(repair_request.get(field), f"repair_request.{field}")
            if grid_info is None or grid_info[grid_key] != expected_extra:
                raise MediaIntegrityError(
                    f"Repair request {field} does not match verified grid_checkpoint."
                )

    frozen_slots = [slot for slot in APPROVED_SLOT_IDS if slot in frozen_slot_hashes]
    derived_selected = [slot for slot in APPROVED_SLOT_IDS if slot not in frozen_slot_hashes]

    declared_selected = repair_request.get("selected_slots")
    if declared_selected is None and "slots" in repair_request:
        declared_selected = repair_request.get("slots")
    if declared_selected is not None:
        if not isinstance(declared_selected, list):
            raise MediaIntegrityError("repair_request selected_slots must be a list of slot IDs.")
        normalized_declared = [str(s or "").strip() for s in declared_selected]
        if any(s not in APPROVED_SLOT_IDS for s in normalized_declared):
            raise MediaIntegrityError(
                f"repair_request selected_slots contains invalid slot IDs: {normalized_declared}."
            )
        if len(set(normalized_declared)) != len(normalized_declared):
            raise MediaIntegrityError("repair_request selected_slots must not contain duplicates.")
        overlap = set(normalized_declared).intersection(frozen_slot_hashes)
        if overlap:
            raise MediaIntegrityError(
                f"repair_request selected_slots overlaps frozen_sha256: {sorted(overlap)}."
            )
        if set(normalized_declared) != set(derived_selected):
            raise MediaIntegrityError(
                "repair_request selected_slots and frozen_sha256 must partition all eight approved slots."
            )
        selected_slots = [slot for slot in APPROVED_SLOT_IDS if slot in set(normalized_declared)]
    else:
        selected_slots = derived_selected

    # Enforce every unselected (frozen) slot is byte-for-byte unchanged.
    for slot_id in frozen_slots:
        expected_sha = frozen_slot_hashes[slot_id]
        actual_sha = by_slot[slot_id]["sha256"]
        if actual_sha != expected_sha:
            raise MediaIntegrityError(
                f"Unselected slot {slot_id} must remain unchanged for repair revision: "
                f"expected frozen sha256 {expected_sha}, got {actual_sha}."
            )

    previous_hashes = _extract_previous_slot_hashes(package)
    changed_slots = [
        slot_id
        for slot_id in selected_slots
        if slot_id in previous_hashes and by_slot[slot_id]["sha256"] != previous_hashes[slot_id]
    ]

    info: dict[str, Any] = {
        "frozen_slots": frozen_slots,
        "selected_slots": selected_slots,
        "frozen_sha256": {slot: frozen_slot_hashes[slot] for slot in frozen_slots},
    }
    if previous_hashes:
        info["changed_slots"] = changed_slots
    for meta_key in ("repair_id", "revision", "requested_at", "reason"):
        if repair_request.get(meta_key) is not None:
            info[meta_key] = repair_request[meta_key]
    return info


def _extract_previous_slot_hashes(package: dict[str, Any]) -> dict[str, str]:
    prior: dict[str, str] = {}
    repair_request = package.get("repair_request")
    if isinstance(repair_request, dict):
        prev_map = repair_request.get("previous_sha256")
        if isinstance(prev_map, dict):
            for key, value in prev_map.items():
                if key in APPROVED_SLOT_IDS and _SHA256_RE.fullmatch(str(value or "").strip()):
                    prior[str(key)] = str(value).strip().lower()
    generated = package.get("generated_media")
    if isinstance(generated, dict):
        manifest = generated.get("manifest")
        if isinstance(manifest, dict):
            for item in manifest.get("images") or []:
                if (
                    isinstance(item, dict)
                    and item.get("slot_id") in APPROVED_SLOT_IDS
                    and _SHA256_RE.fullmatch(str(item.get("sha256") or "").strip())
                ):
                    prior.setdefault(str(item["slot_id"]), str(item["sha256"]).strip().lower())
    return prior


def _thumb_rgb(path: Path, size: tuple[int, int]) -> Image.Image:
    with Image.open(path) as source:
        source.load()
        normalized = ImageOps.exif_transpose(source).convert("RGB")
        return ImageOps.fit(normalized, size, method=Image.Resampling.LANCZOS)


def _image_mad_and_max_block_mad(
    left: Image.Image,
    right: Image.Image,
    *,
    grid: tuple[int, int] = (4, 4),
) -> tuple[float, float]:
    diff = ImageChops.difference(left, right)
    mean_channels = ImageStat.Stat(diff).mean
    global_mad = sum(mean_channels) / len(mean_channels)
    cols, rows = grid
    width, height = diff.size
    cell_w = max(1, width // cols)
    cell_h = max(1, height // rows)
    max_block = 0.0
    for row in range(rows):
        y0 = row * cell_h
        y1 = height if row == rows - 1 else (row + 1) * cell_h
        for col in range(cols):
            x0 = col * cell_w
            x1 = width if col == cols - 1 else (col + 1) * cell_w
            cell_mean = ImageStat.Stat(diff.crop((x0, y0, x1, y1))).mean
            block_mad = sum(cell_mean) / len(cell_mean)
            if block_mad > max_block:
                max_block = block_mad
    return global_mad, max_block


def verify_video_cover(
    cover_path: Path,
    image_records: list[dict[str, Any]],
) -> dict[str, Any]:
    decoded = decode_three_by_four_image(
        cover_path,
        label="slideshow video cover",
        require_jpeg=True,
    )
    cover_thumb = _thumb_rgb(cover_path, (_COVER_THUMB_W, _COVER_THUMB_H))
    slot_thumbs = [_thumb_rgb(Path(item["path"]), (_COVER_THUMB_W, _COVER_THUMB_H)) for item in image_records]
    try:
        main_mad, main_block_mad = _image_mad_and_max_block_mad(cover_thumb, slot_thumbs[0])
        other_mads = [
            _image_mad_and_max_block_mad(cover_thumb, thumb)[0]
            for thumb in slot_thumbs[1:]
        ]
    finally:
        cover_thumb.close()
        for thumb in slot_thumbs:
            thumb.close()

    min_other_mad = min(other_mads) if other_mads else 255.0
    if main_mad > 12.0 or main_block_mad > 28.0:
        raise MediaIntegrityError(
            f"Slideshow video cover does not match approved main_01 image "
            f"(mad={main_mad:.2f}, max_block_mad={main_block_mad:.2f}): {cover_path}"
        )
    if main_mad > min_other_mad + 0.5:
        raise MediaIntegrityError(
            f"Slideshow video cover matches another gallery slot closer than main_01 "
            f"(main_01_mad={main_mad:.2f}, closest_other_mad={min_other_mad:.2f}): {cover_path}"
        )
    return {
        "path": decoded["path"],
        "sha256": decoded["sha256"],
        "decoded_sha256": decoded["decoded_sha256"],
        "width": decoded["width"],
        "height": decoded["height"],
        "matches_slot_id": APPROVED_SLOT_IDS[0],
        "mean_abs_diff": round(main_mad, 3),
        "max_block_abs_diff": round(main_block_mad, 3),
    }


def _subprocess_no_window_kwargs() -> dict[str, Any]:
    if os.name != "nt":
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return {
        "startupinfo": startupinfo,
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
    }


def verify_slideshow_video(
    video_path: Path,
    image_records: list[dict[str, Any]],
    *,
    ffmpeg_executable: str | None = None,
) -> dict[str, Any]:
    if not video_path.is_file() or video_path.suffix.casefold() != ".mp4":
        raise MediaIntegrityError(f"Invalid slideshow video: {video_path}")
    if video_path.stat().st_size <= 0:
        raise MediaIntegrityError(f"Slideshow video file is empty: {video_path}")

    try:
        ffmpeg = ffmpeg_executable or _ffmpeg_executable()
    except SlideshowError as exc:
        raise MediaIntegrityError(str(exc)) from exc

    command = [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-err_detect",
        "explode",
        "-xerror",
        "-v",
        "info",
        "-i",
        str(video_path),
        "-map",
        "0:v:0",
        "-vf",
        f"scale={_VIDEO_THUMB_W}:{_VIDEO_THUMB_H}:flags=area",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-",
    ]
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            timeout=120,
            **_subprocess_no_window_kwargs(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise MediaIntegrityError(f"Could not decode slideshow video with FFmpeg: {exc}") from exc

    stderr_text = proc.stderr.decode("utf-8", errors="replace")
    if proc.returncode != 0:
        detail = stderr_text.strip()[-600:]
        raise MediaIntegrityError(
            f"Slideshow video failed full stream decode (exit {proc.returncode}): {detail}"
        )

    input_section = stderr_text.split("Output #0", 1)[0]
    stream_match = _VIDEO_STREAM_RE.search(input_section)
    if not stream_match:
        raise MediaIntegrityError(f"Slideshow video has no valid readable video stream: {video_path}")
    codec = stream_match.group(1)
    width = int(stream_match.group(2))
    height = int(stream_match.group(3))
    if width <= 0 or height <= 0 or width * 4 != height * 3:
        raise MediaIntegrityError(
            f"Slideshow video stream is not exact 3:4 ({width}x{height}): {video_path}"
        )

    duration_seconds: float | None = None
    dur_match = _DURATION_RE.search(input_section)
    if dur_match:
        hours, minutes, seconds = int(dur_match.group(1)), int(dur_match.group(2)), float(dur_match.group(3))
        duration_seconds = round(hours * 3600 + minutes * 60 + seconds, 3)
        if duration_seconds <= 0:
            raise MediaIntegrityError(f"Slideshow video has non-positive duration: {video_path}")

    frame_size = _VIDEO_THUMB_W * _VIDEO_THUMB_H * 3
    raw_bytes = proc.stdout
    if not raw_bytes or len(raw_bytes) % frame_size != 0:
        raise MediaIntegrityError(f"Slideshow video decoded to an incomplete frame stream: {video_path}")
    frame_count = len(raw_bytes) // frame_size
    if frame_count < len(APPROVED_SLOT_IDS):
        raise MediaIntegrityError(
            f"Slideshow video decoded only {frame_count} frames; at least {len(APPROVED_SLOT_IDS)} required."
        )

    # Sample evenly up to ~128 frames (all frames when frame_count <= 128) to verify exact 8-slot order.
    if frame_count <= 128:
        sampled_indices = list(range(frame_count))
    else:
        step = max(1, frame_count // 120)
        sampled_indices = sorted(set(range(0, frame_count, step)) | {frame_count - 1})

    slot_thumbs = [_thumb_rgb(Path(item["path"]), (_VIDEO_THUMB_W, _VIDEO_THUMB_H)) for item in image_records]
    matched_frame_indices: list[int] = []
    try:
        frame_images = [
            Image.frombytes(
                "RGB",
                (_VIDEO_THUMB_W, _VIDEO_THUMB_H),
                raw_bytes[idx * frame_size : (idx + 1) * frame_size],
            )
            for idx in sampled_indices
        ]
        try:
            # Precompute global MAD matrix for sampled frames x 8 slots.
            mad_matrix: list[list[float]] = []
            for frame_img in frame_images:
                row = []
                for slot_thumb in slot_thumbs:
                    diff = ImageChops.difference(frame_img, slot_thumb)
                    mean_ch = ImageStat.Stat(diff).mean
                    row.append(sum(mean_ch) / len(mean_ch))
                mad_matrix.append(row)

            cursor = -1
            for slot_idx, slot_id in enumerate(APPROVED_SLOT_IDS):
                found_sample_pos: int | None = None
                for sample_pos in range(cursor + 1, len(sampled_indices)):
                    slot_mad = mad_matrix[sample_pos][slot_idx]
                    best_mad = min(mad_matrix[sample_pos])
                    if slot_mad > 18.0 or slot_mad > best_mad + 1.5:
                        continue
                    _, max_block = _image_mad_and_max_block_mad(
                        frame_images[sample_pos], slot_thumbs[slot_idx]
                    )
                    if max_block <= 36.0:
                        found_sample_pos = sample_pos
                        break
                if found_sample_pos is None:
                    raise MediaIntegrityError(
                        "Slideshow video frames do not match the approved eight-image gallery order "
                        f"at slot {slot_id}: {video_path}"
                    )
                matched_frame_indices.append(sampled_indices[found_sample_pos])
                cursor = found_sample_pos
        finally:
            for frame_img in frame_images:
                frame_img.close()
    finally:
        for slot_thumb in slot_thumbs:
            slot_thumb.close()

    return {
        "path": str(video_path),
        "sha256": sha256_file(video_path),
        "width": width,
        "height": height,
        "codec": codec,
        "frame_count": frame_count,
        "duration_seconds": duration_seconds,
        "matched_slot_order": list(APPROVED_SLOT_IDS),
        "matched_frame_indices": matched_frame_indices,
        "full_decode_verified": True,
    }


def compute_media_revision_sha256(
    *,
    images: list[dict[str, Any]],
    video_sha256: str,
    video_cover_sha256: str,
    grid_checkpoint: dict[str, str] | None = None,
) -> str:
    core: dict[str, Any] = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "images": [
            {
                "slot_id": str(item["slot_id"]),
                "sha256": str(item["sha256"]).lower(),
                "decoded_sha256": str(item["decoded_sha256"]).lower(),
            }
            for item in images
        ],
        "video_sha256": str(video_sha256).lower(),
        "video_cover_sha256": str(video_cover_sha256).lower(),
    }
    if grid_checkpoint is not None:
        core["grid_checkpoint"] = {
            "raw_grid_sha256": str(grid_checkpoint["raw_grid_sha256"]).lower(),
            "white_anchor_sha256": str(grid_checkpoint["white_anchor_sha256"]).lower(),
        }
    return _canonical_sha256(core)


def build_media_manifest(
    *,
    image_records: list[dict[str, Any]],
    video_info: dict[str, Any],
    cover_info: dict[str, Any],
    grid_info: dict[str, str] | None,
    repair_info: dict[str, Any] | None,
) -> dict[str, Any]:
    manifest_images = [
        {
            "slot_id": item["slot_id"],
            "path": item["path"],
            "sha256": item["sha256"],
            "decoded_sha256": item["decoded_sha256"],
            "width": item["width"],
            "height": item["height"],
        }
        for item in image_records
    ]
    revision_sha = compute_media_revision_sha256(
        images=manifest_images,
        video_sha256=video_info["sha256"],
        video_cover_sha256=cover_info["sha256"],
        grid_checkpoint=grid_info,
    )
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "media_revision_sha256": revision_sha,
        "slot_order": list(APPROVED_SLOT_IDS),
        "images": manifest_images,
        "video": video_info,
        "video_cover": cover_info,
        "grid_checkpoint": grid_info,
        "repair": repair_info,
    }


def verify_staged_media_package(
    package: dict[str, Any],
    *,
    image_entries: list[str],
    video_path: Path,
    cover_path: Path,
    require_grid_checkpoint: bool,
    verify_existing_manifest: bool,
    ffmpeg_executable: str | None = None,
) -> dict[str, Any]:
    image_records = validate_ordered_gallery_images(image_entries)
    grid_info = verify_grid_checkpoint(package, required=require_grid_checkpoint)
    repair_info = validate_repair_request(package, image_records, grid_info)

    stored_manifest = None
    generated_media = package.get("generated_media")
    if isinstance(generated_media, dict) and "manifest" in generated_media and generated_media["manifest"] is not None:
        stored_manifest = generated_media["manifest"]

    # When uploading a manifest-backed package, verify frozen file hashes against the manifest
    # first so on-disk tampering produces an immediate, exact hash-drift error before video decode.
    if verify_existing_manifest and stored_manifest is not None:
        _verify_stored_manifest_file_hashes(
            stored_manifest=stored_manifest,
            image_records=image_records,
            video_path=video_path,
            cover_path=cover_path,
            package_grid=grid_info,
        )

    cover_info = verify_video_cover(cover_path, image_records)
    video_info = verify_slideshow_video(video_path, image_records, ffmpeg_executable=ffmpeg_executable)

    computed_manifest = build_media_manifest(
        image_records=image_records,
        video_info=video_info,
        cover_info=cover_info,
        grid_info=grid_info,
        repair_info=repair_info,
    )

    if verify_existing_manifest and stored_manifest is not None:
        _verify_stored_manifest_matches(
            stored_manifest=stored_manifest,
            computed_manifest=computed_manifest,
            package_grid=grid_info,
        )

    return {
        "source_files": [{"slot_id": item["slot_id"], "path": item["path"]} for item in image_records],
        "image_records": image_records,
        "video_info": video_info,
        "cover_info": cover_info,
        "grid_info": grid_info,
        "repair_info": repair_info,
        "manifest": computed_manifest,
        "has_stored_manifest": stored_manifest is not None,
        "media_revision_sha256": computed_manifest["media_revision_sha256"],
    }


def _verify_stored_manifest_file_hashes(
    *,
    stored_manifest: Any,
    image_records: list[dict[str, Any]],
    video_path: Path,
    cover_path: Path,
    package_grid: dict[str, str] | None,
) -> None:
    if not isinstance(stored_manifest, dict):
        raise MediaIntegrityError("generated_media.manifest must be an object.")
    if stored_manifest.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        raise MediaIntegrityError(
            f"Unsupported generated_media.manifest schema_version: {stored_manifest.get('schema_version')!r}."
        )
    if stored_manifest.get("slot_order") != list(APPROVED_SLOT_IDS):
        raise MediaIntegrityError("generated_media.manifest slot_order does not match approved slot order.")
    stored_images = stored_manifest.get("images")
    if not isinstance(stored_images, list) or len(stored_images) != len(APPROVED_SLOT_IDS):
        raise MediaIntegrityError("generated_media.manifest must list all eight approved slot images.")
    for stored, actual in zip(stored_images, image_records, strict=True):
        if not isinstance(stored, dict):
            raise MediaIntegrityError("generated_media.manifest image entry must be an object.")
        if str(stored.get("slot_id") or "") != actual["slot_id"]:
            raise MediaIntegrityError(
                f"Manifest slot mismatch: expected {actual['slot_id']}, got {stored.get('slot_id')!r}."
            )
        expected_sha = _normalize_sha256(stored.get("sha256"), f"manifest.images[{actual['slot_id']}].sha256")
        if expected_sha != actual["sha256"]:
            raise MediaIntegrityError(
                f"Staged image hash drift detected for {actual['slot_id']}: "
                f"manifest has {expected_sha}, disk has {actual['sha256']}."
            )
        expected_decoded = _normalize_sha256(
            stored.get("decoded_sha256"), f"manifest.images[{actual['slot_id']}].decoded_sha256"
        )
        if expected_decoded != actual["decoded_sha256"]:
            raise MediaIntegrityError(
                f"Staged image decoded content drift detected for {actual['slot_id']}."
            )
    stored_video = stored_manifest.get("video")
    if not isinstance(stored_video, dict):
        raise MediaIntegrityError("generated_media.manifest.video must be an object.")
    expected_video_sha = _normalize_sha256(stored_video.get("sha256"), "manifest.video.sha256")
    actual_video_sha = sha256_file(video_path)
    if expected_video_sha != actual_video_sha:
        raise MediaIntegrityError(
            f"Slideshow video hash drift detected: manifest has {expected_video_sha}, "
            f"disk has {actual_video_sha}."
        )
    stored_cover = stored_manifest.get("video_cover")
    if not isinstance(stored_cover, dict):
        raise MediaIntegrityError("generated_media.manifest.video_cover must be an object.")
    expected_cover_sha = _normalize_sha256(stored_cover.get("sha256"), "manifest.video_cover.sha256")
    actual_cover_sha = sha256_file(cover_path)
    if expected_cover_sha != actual_cover_sha:
        raise MediaIntegrityError(
            f"Slideshow video cover hash drift detected: manifest has {expected_cover_sha}, "
            f"disk has {actual_cover_sha}."
        )
    stored_grid = stored_manifest.get("grid_checkpoint")
    if stored_grid is not None:
        if not isinstance(stored_grid, dict):
            raise MediaIntegrityError("generated_media.manifest.grid_checkpoint must be an object.")
        expected_grid_sha = _normalize_sha256(
            stored_grid.get("raw_grid_sha256"), "manifest.grid_checkpoint.raw_grid_sha256"
        )
        expected_anchor_sha = _normalize_sha256(
            stored_grid.get("white_anchor_sha256"), "manifest.grid_checkpoint.white_anchor_sha256"
        )
        if package_grid is None:
            verify_grid_checkpoint({"grid_checkpoint": stored_grid}, required=True)
        else:
            if package_grid["raw_grid_sha256"] != expected_grid_sha:
                raise MediaIntegrityError("Manifest raw_grid_sha256 does not match package grid_checkpoint.")
            if package_grid["white_anchor_sha256"] != expected_anchor_sha:
                raise MediaIntegrityError("Manifest white_anchor_sha256 does not match package grid_checkpoint.")


def _verify_stored_manifest_matches(
    *,
    stored_manifest: Any,
    computed_manifest: dict[str, Any],
    package_grid: dict[str, str] | None,
) -> None:
    if not isinstance(stored_manifest, dict):
        raise MediaIntegrityError("generated_media.manifest must be an object.")
    if stored_manifest.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        raise MediaIntegrityError(
            f"Unsupported generated_media.manifest schema_version: {stored_manifest.get('schema_version')!r}."
        )
    if stored_manifest.get("slot_order") != list(APPROVED_SLOT_IDS):
        raise MediaIntegrityError("generated_media.manifest slot_order does not match approved slot order.")

    stored_images = stored_manifest.get("images")
    if not isinstance(stored_images, list) or len(stored_images) != len(APPROVED_SLOT_IDS):
        raise MediaIntegrityError("generated_media.manifest must list all eight approved slot images.")
    for stored, actual in zip(stored_images, computed_manifest["images"], strict=True):
        if not isinstance(stored, dict):
            raise MediaIntegrityError("generated_media.manifest image entry must be an object.")
        if str(stored.get("slot_id") or "") != actual["slot_id"]:
            raise MediaIntegrityError(
                f"Manifest slot mismatch: expected {actual['slot_id']}, got {stored.get('slot_id')!r}."
            )
        expected_sha = _normalize_sha256(stored.get("sha256"), f"manifest.images[{actual['slot_id']}].sha256")
        if expected_sha != actual["sha256"]:
            raise MediaIntegrityError(
                f"Staged image hash drift detected for {actual['slot_id']}: "
                f"manifest has {expected_sha}, disk has {actual['sha256']}."
            )
        expected_decoded = _normalize_sha256(
            stored.get("decoded_sha256"), f"manifest.images[{actual['slot_id']}].decoded_sha256"
        )
        if expected_decoded != actual["decoded_sha256"]:
            raise MediaIntegrityError(
                f"Staged image decoded content drift detected for {actual['slot_id']}."
            )

    stored_video = stored_manifest.get("video")
    if not isinstance(stored_video, dict):
        raise MediaIntegrityError("generated_media.manifest.video must be an object.")
    expected_video_sha = _normalize_sha256(stored_video.get("sha256"), "manifest.video.sha256")
    if expected_video_sha != computed_manifest["video"]["sha256"]:
        raise MediaIntegrityError(
            f"Slideshow video hash drift detected: manifest has {expected_video_sha}, "
            f"disk has {computed_manifest['video']['sha256']}."
        )

    stored_cover = stored_manifest.get("video_cover")
    if not isinstance(stored_cover, dict):
        raise MediaIntegrityError("generated_media.manifest.video_cover must be an object.")
    expected_cover_sha = _normalize_sha256(stored_cover.get("sha256"), "manifest.video_cover.sha256")
    if expected_cover_sha != computed_manifest["video_cover"]["sha256"]:
        raise MediaIntegrityError(
            f"Slideshow video cover hash drift detected: manifest has {expected_cover_sha}, "
            f"disk has {computed_manifest['video_cover']['sha256']}."
        )

    stored_grid = stored_manifest.get("grid_checkpoint")
    if stored_grid is not None:
        if not isinstance(stored_grid, dict):
            raise MediaIntegrityError("generated_media.manifest.grid_checkpoint must be an object.")
        expected_grid_sha = _normalize_sha256(stored_grid.get("raw_grid_sha256"), "manifest.grid_checkpoint.raw_grid_sha256")
        expected_anchor_sha = _normalize_sha256(
            stored_grid.get("white_anchor_sha256"), "manifest.grid_checkpoint.white_anchor_sha256"
        )
        if package_grid is None:
            # Verify files referenced by manifest grid_checkpoint directly when package lacks grid_checkpoint.
            verify_grid_checkpoint({"grid_checkpoint": stored_grid}, required=True)
        else:
            if package_grid["raw_grid_sha256"] != expected_grid_sha:
                raise MediaIntegrityError("Manifest raw_grid_sha256 does not match package grid_checkpoint.")
            if package_grid["white_anchor_sha256"] != expected_anchor_sha:
                raise MediaIntegrityError("Manifest white_anchor_sha256 does not match package grid_checkpoint.")

    expected_revision_sha = _normalize_sha256(
        stored_manifest.get("media_revision_sha256"), "manifest.media_revision_sha256"
    )
    recomputed_for_stored = compute_media_revision_sha256(
        images=stored_images,
        video_sha256=expected_video_sha,
        video_cover_sha256=expected_cover_sha,
        grid_checkpoint=stored_grid,
    )
    if expected_revision_sha != recomputed_for_stored:
        raise MediaIntegrityError(
            "generated_media.manifest media_revision_sha256 does not match manifest contents."
        )
    if package_grid is not None and stored_grid is not None:
        if expected_revision_sha != computed_manifest["media_revision_sha256"]:
            raise MediaIntegrityError(
                "generated_media.manifest media_revision_sha256 does not match current staged media."
            )


def _current_media_hash_map(verified_media: dict[str, Any]) -> dict[str, str]:
    hashes = {item["slot_id"]: item["sha256"] for item in verified_media["image_records"]}
    hashes["slideshow_video"] = verified_media["video_info"]["sha256"]
    hashes["video_cover"] = verified_media["cover_info"]["sha256"]
    return hashes


def _ordered_gallery_from_pictures(pictures: Any) -> list[str]:
    if not isinstance(pictures, dict):
        return []
    return list(
        dict.fromkeys(
            [str(u).strip() for u in (pictures.get("primary_photo") or []) if str(u or "").strip()]
            + [str(u).strip() for u in (pictures.get("photo") or []) if str(u or "").strip()]
        )
    )


def _extract_verified_gallery_from_record(record: Any, product_id: int) -> list[str] | None:
    if not isinstance(record, dict):
        return None
    verification = record.get("media_verification")
    if not isinstance(verification, dict) or verification.get("confirmed") is not True:
        return None
    readback = record.get("media_readback")
    if not isinstance(readback, dict):
        return None
    pictures = readback.get("pictures") or {}
    if str(pictures.get("product_id") or "") != str(product_id):
        return None
    ordered = _ordered_gallery_from_pictures(pictures)
    if len(ordered) == len(APPROVED_SLOT_IDS):
        return ordered
    return None


def extract_previous_verified_gallery(
    package: dict[str, Any],
    *,
    product_id: int,
    prior_progress: dict[str, Any] | None = None,
) -> list[str] | dict[str, str] | None:
    repair_request = package.get("repair_request")
    if isinstance(repair_request, dict):
        for key in ("previous_verified_gallery", "verified_gallery_urls"):
            candidate = repair_request.get(key)
            if isinstance(candidate, (list, dict)) and len(candidate) == len(APPROVED_SLOT_IDS):
                return candidate
    if isinstance(package.get("previous_verified_gallery"), (list, dict)):
        candidate = package["previous_verified_gallery"]
        if len(candidate) == len(APPROVED_SLOT_IDS):
            return candidate
    for container in (package.get("result"), prior_progress):
        extracted = _extract_verified_gallery_from_record(container, product_id)
        if extracted:
            return extracted

    repair_history = package.get("repair_history")
    if isinstance(repair_history, list) and repair_history:
        def _parse_revision(value: Any) -> int | None:
            if isinstance(value, bool) or value is None or isinstance(value, float):
                return None
            if isinstance(value, str):
                text = value.strip()
                if not text.isdigit():
                    return None
                parsed = int(text)
            elif isinstance(value, int):
                parsed = value
            else:
                return None
            return parsed if parsed >= 1 else None

        def _extract_revision(mapping: dict[str, Any], keys: tuple[str, ...]) -> tuple[bool, int | None]:
            found: list[int] = []
            for key in keys:
                if key in mapping and mapping.get(key) is not None:
                    parsed = _parse_revision(mapping.get(key))
                    if parsed is None:
                        return False, None
                    found.append(parsed)
            if not found:
                return True, None
            if len(set(found)) != 1:
                return False, None
            return True, found[0]

        req_ok, req_rev = (
            _extract_revision(repair_request, ("revision", "media_revision"))
            if isinstance(repair_request, dict)
            else (True, None)
        )
        pkg_ok, pkg_rev = _extract_revision(package, ("media_revision",))
        if not req_ok or not pkg_ok:
            return None
        if req_rev is not None and pkg_rev is not None and req_rev != pkg_rev:
            return None
        current_revision = req_rev if req_rev is not None else pkg_rev

        latest_entry = repair_history[-1]
        if not isinstance(latest_entry, dict):
            return None
        entry_ok, entry_rev = _extract_revision(latest_entry, ("revision", "media_revision"))
        if not entry_ok:
            return None
        if current_revision is not None:
            if current_revision <= 1 or entry_rev != current_revision - 1:
                return None

        for container in (latest_entry.get("result"), latest_entry.get("upload_progress")):
            if isinstance(container, dict):
                raw_pid = container.get("product_id")
                if raw_pid not in (None, "") and str(raw_pid) != str(product_id):
                    continue
            extracted = _extract_verified_gallery_from_record(container, product_id)
            if extracted:
                return extracted
        return None

    upload_history = package.get("upload_history")
    if isinstance(upload_history, list):
        for entry in reversed(upload_history):
            if isinstance(entry, dict):
                extracted = _extract_verified_gallery_from_record(entry.get("upload_progress"), product_id)
                if extracted:
                    return extracted
    return None


def reconcile_upload_progress(
    package: dict[str, Any],
    *,
    product_id: int,
    verified_media: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (active_progress, readback_context) while preventing stale receipts across revisions
    and enforcing media hash integrity on retry of the same revision."""
    raw_progress = dict(package.get("upload_progress") or {})
    if raw_progress.get("product_id") not in (None, product_id):
        raise MediaIntegrityError("Media upload checkpoint belongs to another product.")

    current_revision = verified_media["media_revision_sha256"]
    current_hashes = _current_media_hash_map(verified_media)
    previous_verified_gallery = extract_previous_verified_gallery(
        package,
        product_id=product_id,
        prior_progress=raw_progress,
    )

    repair_info = verified_media.get("repair_info") or {}
    unchanged_slots = list(repair_info.get("frozen_slots") or [])
    changed_slots = list(repair_info.get("selected_slots") or [])

    readback_context: dict[str, Any] = {
        "previous_verified_gallery": previous_verified_gallery,
        "unchanged_slots": unchanged_slots or None,
        "changed_slots": changed_slots or None,
    }

    media_ready_at = str(package.get("media_ready_at") or "").strip()
    upload_checked_at = str(package.get("upload_checked_at") or "").strip()

    if not raw_progress:
        fresh = {
            "product_id": product_id,
            "media_revision_sha256": current_revision,
            "media_hashes": current_hashes,
            "media_ready_at": media_ready_at,
        }
        return fresh, readback_context

    saved_revision = raw_progress.get("media_revision_sha256")
    saved_media_ready_at = str(raw_progress.get("media_ready_at") or "").strip()
    restaged_after_upload = bool(
        (media_ready_at and saved_media_ready_at and media_ready_at != saved_media_ready_at)
        or (media_ready_at and upload_checked_at and media_ready_at > upload_checked_at)
    )

    # Case 1: Package has a verified stored manifest for a NEW revision, or was explicitly re-staged
    # after the last upload check -> discard stale upload receipts from the prior revision.
    if (
        (verified_media["has_stored_manifest"] and saved_revision is not None and str(saved_revision).strip().lower() != current_revision)
        or restaged_after_upload
    ):
        fresh = {
            "product_id": product_id,
            "media_revision_sha256": current_revision,
            "media_hashes": current_hashes,
            "media_ready_at": media_ready_at,
            "superseded_revision_sha256": (
                str(saved_revision).strip().lower() if saved_revision is not None else "legacy_pre_manifest"
            ),
        }
        return fresh, readback_context

    # Case 2: Retry of the SAME staged revision -> verify EVERY saved media hash matches disk
    # before reusing any saved publication or Seller API submission receipts!
    saved_hashes = raw_progress.get("media_hashes")
    if isinstance(saved_hashes, dict):
        for slot_key, expected_sha in current_hashes.items():
            recorded = saved_hashes.get(slot_key)
            if recorded is not None and str(recorded).strip().lower() != expected_sha:
                raise MediaIntegrityError(
                    f"Upload retry aborted: media hash changed for {slot_key} "
                    f"(checkpoint has {recorded}, disk has {expected_sha})."
                )

    if saved_revision is not None and str(saved_revision).strip().lower() != current_revision:
        raise MediaIntegrityError(
            "Upload retry aborted: staged media revision hash changed on disk without re-staging."
        )

    public_media = raw_progress.get("public_media")
    if isinstance(public_media, dict) and isinstance(public_media.get("items"), list):
        published_by_slot: dict[str, dict[str, Any]] = {}
        for item in public_media["items"]:
            if isinstance(item, dict) and item.get("slot_id"):
                published_by_slot[str(item["slot_id"])] = item
        for slot_key, actual_sha in current_hashes.items():
            published = published_by_slot.get(slot_key)
            if not published:
                raise MediaIntegrityError(
                    f"Upload retry checkpoint public_media is missing slot {slot_key}."
                )
            published_sha = str(published.get("sha256") or "").strip().lower()
            if published_sha and published_sha != actual_sha:
                if saved_revision is None and package.get("repair_request"):
                    # Repair revision on a package with legacy upload_progress: discard stale receipts.
                    fresh = {
                        "product_id": product_id,
                        "media_revision_sha256": current_revision,
                        "media_hashes": current_hashes,
                        "media_ready_at": media_ready_at,
                        "superseded_revision_sha256": "legacy_pre_repair",
                    }
                    return fresh, readback_context
                raise MediaIntegrityError(
                    f"Upload retry aborted: published media hash mismatch for {slot_key} "
                    f"(published {published_sha}, disk {actual_sha})."
                )

    raw_progress["product_id"] = product_id
    raw_progress["media_revision_sha256"] = current_revision
    raw_progress["media_hashes"] = current_hashes
    raw_progress["media_ready_at"] = media_ready_at
    return raw_progress, readback_context


def _is_ozon_cdn_image_url(value: str) -> bool:
    parsed = urlparse(str(value or "").strip())
    host = (parsed.hostname or "").lower()
    return (
        parsed.scheme == "https"
        and (host == "ozone.ru" or host.endswith(".ozone.ru"))
        and Path(parsed.path).suffix.lower() in {".jpg", ".jpeg", ".webp", ".png", ".avif"}
    )


def _is_ozon_video_url(value: str) -> bool:
    parsed = urlparse(str(value or "").strip())
    host = (parsed.hostname or "").lower()
    return (
        parsed.scheme == "https"
        and host.endswith(".ozone.ru")
        and parsed.path.startswith("/vod/")
        and parsed.path.endswith(".mp4")
    )


def _normalize_slot_url_map(
    raw: list[str] | dict[str, str] | None,
    slot_ids: tuple[str, ...],
) -> dict[str, str]:
    if raw is None:
        return {}
    if isinstance(raw, dict):
        result: dict[str, str] = {}
        for slot_id in slot_ids:
            val = str(raw.get(slot_id) or "").strip()
            if val:
                result[slot_id] = val
        return result
    if isinstance(raw, list) and len(raw) == len(slot_ids):
        return {
            slot_id: str(url or "").strip()
            for slot_id, url in zip(slot_ids, raw, strict=True)
            if str(url or "").strip()
        }
    return {}


def _corroborated_urls_from_picture_import(
    picture_import: dict[str, Any] | None,
    *,
    product_id: int,
    slot_ids: tuple[str, ...],
    gallery_urls: list[str],
) -> dict[str, str]:
    if not isinstance(picture_import, dict):
        return {}
    pictures = picture_import.get("pictures")
    if not isinstance(pictures, list) or not pictures:
        return {}

    matching: list[dict[str, Any]] = []
    for entry in pictures:
        if not isinstance(entry, dict):
            continue
        entry_pid = entry.get("product_id")
        if entry_pid is not None and str(entry_pid) != str(product_id):
            continue
        state = str(entry.get("state") or "").strip().casefold()
        if state not in _OK_PICTURE_IMPORT_STATES:
            continue
        url = str(entry.get("url") or "").strip()
        if not url.startswith("https://"):
            continue
        matching.append(entry)

    if not matching:
        return {}

    url_to_slot = {url: slot_id for slot_id, url in zip(slot_ids, gallery_urls, strict=True)}
    corroborated: dict[str, str] = {}

    # Explicit per-entry source_url / original_url / slot_id corroboration first.
    explicit_found = False
    for entry in matching:
        target_slot = str(entry.get("slot_id") or "").strip()
        source_url = str(entry.get("source_url") or entry.get("original_url") or "").strip()
        if not target_slot and source_url in url_to_slot:
            target_slot = url_to_slot[source_url]
        if target_slot in slot_ids:
            explicit_found = True
            candidate_url = str(entry.get("url") or "").strip()
            if candidate_url == gallery_urls[slot_ids.index(target_slot)] or _is_ozon_cdn_image_url(candidate_url):
                corroborated[target_slot] = candidate_url
    if explicit_found:
        return corroborated

    # Positional corroboration when picture_import returns all 8 ordered uploaded/imported URLs for this product.
    if len(matching) == len(slot_ids):
        primaries = [entry for entry in matching if entry.get("is_primary") is True]
        others = [entry for entry in matching if entry.get("is_primary") is not True]
        ordered = primaries + others
        urls = [str(entry.get("url") or "").strip() for entry in ordered]
        if len(set(urls)) == len(slot_ids):
            for idx, (slot_id, url) in enumerate(zip(slot_ids, urls, strict=True)):
                if url == gallery_urls[idx] or _is_ozon_cdn_image_url(url):
                    corroborated[slot_id] = url
    return corroborated


def verify_media_readback(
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
    rows = task.get("items") or []
    row = next(
        (
            item
            for item in rows
            if isinstance(item, dict)
            and str(item.get("offer_id") or "") == offer_id
            and str(item.get("product_id") or "") == str(product_id)
        ),
        {},
    )
    blocking = [
        error
        for error in row.get("errors") or []
        if "warning" not in str(error.get("level") or "").casefold()
    ]
    task_ok = str(row.get("status") or "").casefold() in {"imported", "success", "processed"} and not blocking

    slot_ids = tuple(expected_slot_ids) if expected_slot_ids is not None else APPROVED_SLOT_IDS
    pictures = readback.get("pictures") or {}
    current = _ordered_gallery_from_pictures(pictures)
    previous = before.get("pictures") or {}
    old_ordered = _ordered_gallery_from_pictures(previous)
    old_urls = set(old_ordered)

    prev_verified_map = _normalize_slot_url_map(previous_verified_gallery, slot_ids)
    corroborated_map = _corroborated_urls_from_picture_import(
        picture_import,
        product_id=product_id,
        slot_ids=slot_ids,
        gallery_urls=gallery_urls,
    )
    for slot_id, url in _normalize_slot_url_map(corroborated_slot_urls, slot_ids).items():
        if slot_id in slot_ids:
            idx = slot_ids.index(slot_id)
            if idx < len(gallery_urls) and (url == gallery_urls[idx] or _is_ozon_cdn_image_url(url)):
                corroborated_map[slot_id] = url

    unchanged_set: set[str]
    explicit_slot_partition = unchanged_slots is not None or changed_slots is not None
    if unchanged_slots is not None:
        unchanged_set = {str(s) for s in unchanged_slots if str(s) in slot_ids}
    elif changed_slots is not None and prev_verified_map:
        changed_explicit = {str(s) for s in changed_slots if str(s) in slot_ids}
        unchanged_set = {s for s in slot_ids if s not in changed_explicit}
    else:
        unchanged_set = set()

    structural_gallery_ok = (
        str(pictures.get("product_id") or "") == str(product_id)
        and len(slot_ids) == 8
        and len(gallery_urls) == 8
        and len(current) == 8
        and not pictures.get("errors")
    )

    slot_verifications: list[dict[str, Any]] = []
    uncertain_cdn_slots: list[str] = []
    confirmed_statuses = {"direct_submitted_url", "corroborated_cdn", "stable_previous_verified_cdn"}

    if structural_gallery_ok:
        for idx, slot_id in enumerate(slot_ids):
            submitted = str(gallery_urls[idx])
            actual = str(current[idx])
            corroborated = corroborated_map.get(slot_id)
            prev_verified = prev_verified_map.get(slot_id)
            is_unchanged = slot_id in unchanged_set
            can_use_stable_prev = bool(
                prev_verified
                and actual == prev_verified
                and (_is_ozon_cdn_image_url(prev_verified) or prev_verified in old_urls)
            )

            if is_unchanged:
                if actual == submitted:
                    status = "direct_submitted_url"
                elif corroborated and actual == corroborated:
                    status = "corroborated_cdn"
                elif can_use_stable_prev:
                    status = "stable_previous_verified_cdn"
                elif _is_ozon_cdn_image_url(actual) and actual not in old_urls:
                    status = "uncertain_staged_cdn"
                    uncertain_cdn_slots.append(slot_id)
                else:
                    status = "unmatched_url"
            elif not explicit_slot_partition and prev_verified_map and can_use_stable_prev:
                status = "stable_previous_verified_cdn"
            else:
                # New or explicitly changed slot: must not remain stale.
                if actual in old_urls or (prev_verified and actual == prev_verified):
                    status = "stale_unchanged"
                elif actual == submitted:
                    status = "direct_submitted_url"
                elif corroborated and actual == corroborated:
                    status = "corroborated_cdn"
                elif _is_ozon_cdn_image_url(actual):
                    status = "uncertain_staged_cdn"
                    uncertain_cdn_slots.append(slot_id)
                else:
                    status = "unmatched_url"

            slot_verifications.append(
                {
                    "index": idx,
                    "slot_id": slot_id,
                    "status": status,
                    "confirmed": status in confirmed_statuses,
                    "unchanged_slot": is_unchanged,
                    "submitted_url": submitted,
                    "actual_url": actual,
                    "corroborated_url": corroborated,
                    "previous_verified_url": prev_verified,
                }
            )

        # If no slot partition was specified and EVERY slot stayed at previous_verified_gallery,
        # treat the gallery as stale (at least one slot must have newly updated).
        if (
            not explicit_slot_partition
            and slot_verifications
            and all(item["status"] == "stable_previous_verified_cdn" for item in slot_verifications)
        ):
            for item in slot_verifications:
                item["status"] = "stale_unchanged"
                item["confirmed"] = False

    gallery_ok = structural_gallery_ok and len(slot_verifications) == 8 and all(
        item["confirmed"] for item in slot_verifications
    )

    if not structural_gallery_ok:
        gallery_match_mode = "unconfirmed"
    elif gallery_ok:
        statuses = {item["status"] for item in slot_verifications}
        if statuses == {"direct_submitted_url"}:
            gallery_match_mode = "direct_submitted_urls"
        elif "stable_previous_verified_cdn" in statuses:
            gallery_match_mode = "partial_repair_verified"
        elif statuses == {"corroborated_cdn"}:
            gallery_match_mode = "corroborated_cdn"
        else:
            gallery_match_mode = "direct_and_corroborated"
    elif uncertain_cdn_slots and all(
        item["confirmed"] or item["status"] == "uncertain_staged_cdn"
        for item in slot_verifications
    ):
        gallery_match_mode = "uncertain_staged_cdn"
    else:
        gallery_match_mode = "unconfirmed"

    # Video attribute readback verification (preserves flat/nested complex_attributes and category kinds).
    attributes_row = readback.get("attributes") or {}

    def video_values(record: dict[str, Any]) -> dict[str, list[str]]:
        values: dict[str, list[str]] = {}

        def collect(items: list[dict[str, Any]]) -> None:
            for item in items:
                if not isinstance(item, dict):
                    continue
                if item.get("id") is not None:
                    values.setdefault(str(item["id"]), []).extend(
                        str(value.get("value") or "")
                        for value in item.get("values") or []
                        if isinstance(value, dict)
                    )
                collect(item.get("attributes") or [])

        collect(record.get("attributes") or [])
        collect(record.get("complex_attributes") or [])
        return values

    attributes = video_values(attributes_row)
    expected = [
        field
        for field in video_template_fields
        if isinstance(field, dict) and field.get("kind") in {"video_url", "video_cover_url"}
    ]
    actual_video = {
        str(field["attribute_id"]): attributes.get(str(field["attribute_id"]), [])
        for field in expected
    }
    direct_video = bool(actual_video) and all(video_url in values for values in actual_video.values())
    previous_values = video_values(before.get("attributes") or {})
    previous_videos = {
        value
        for field in expected
        for value in previous_values.get(str(field["attribute_id"]), [])
    }
    shared = set.intersection(*(set(values) for values in actual_video.values())) if actual_video else set()
    cdn_video = any(value not in previous_videos and _is_ozon_video_url(value) for value in shared)
    video_ok = (
        str(attributes_row.get("id") or "") == str(product_id)
        and bool(expected)
        and (direct_video or cdn_video)
    )

    cover_fields = {
        str(field["attribute_id"])
        for field in video_template_fields
        if isinstance(field, dict) and field.get("kind") == "video_cover_image_url"
    }
    cover_ok: bool | None = None
    if cover_fields:
        def matches_cover(field_id: str) -> bool:
            values = attributes.get(field_id, [])
            if video_cover_url and video_cover_url in values:
                return True
            for value in set(values).difference(previous_values.get(field_id, [])):
                if _is_ozon_cdn_image_url(value):
                    return True
            return False

        cover_ok = str(attributes_row.get("id") or "") == str(product_id) and all(
            matches_cover(key) for key in cover_fields
        )

    return {
        "confirmed": bool(task_ok and gallery_ok and video_ok and cover_ok is not False),
        "import_task_confirmed": bool(task_ok),
        "gallery_confirmed": bool(gallery_ok),
        "gallery_image_count": len(current),
        "gallery_match_mode": gallery_match_mode,
        "gallery_slot_verifications": slot_verifications,
        "uncertain_cdn_slots": uncertain_cdn_slots,
        "video_fields_confirmed": bool(video_ok),
        "cover_image_field_confirmed": cover_ok,
        "video_attribute_values": actual_video,
        "blocking_errors": blocking,
        "video_match_mode": (
            "submitted_url" if direct_video else "new_ozon_cdn_asset" if cdn_video else "unconfirmed"
        ),
        "verification_scope": (
            "Matching Seller import processed, exact per-slot gallery verification (direct submitted URL, "
            "corroborated CDN mapping, or stable previously verified CDN for unchanged repair slots; "
            "uncorroborated staged CDN URLs are reported uncertain without exact proof), video URL or a new "
            "shared Ozon CDN video asset, and a cover image when the category exposes its own poster field. "
            "Buyer playback and pixel-level remote CDN content equivalence are not verified."
        ),
    }
