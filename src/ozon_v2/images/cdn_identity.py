from __future__ import annotations

import contextlib
import math
import ssl
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from PIL import Image, ImageChops, ImageOps, ImageStat, UnidentifiedImageError


ALLOWED_CDN_HOST = "ir.ozone.ru"
DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_BYTES = 10 * 1024 * 1024
DEFAULT_MAX_PIXELS = 16_000_000
DEFAULT_MAX_REDIRECTS = 3

_READ_CHUNK_SIZE = 64 * 1024
_REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})
_USER_AGENT = "OzonV2CdnIdentityVerifier/1.0"

_CANONICAL_MAX_EDGE = 128
_CANONICAL_MIN_EDGE = 32
_TILE_GRID = 4
_MIN_IMAGE_EDGE = 32
_MAX_ASPECT_RATIO_DELTA = 0.025
_MIN_RGB_STD = 8.0
_MAX_GLOBAL_MAE = 6.0
_MAX_GLOBAL_RMS = 10.0
_MAX_TILE_MAE = 9.0
_MAX_TILE_RMS = 15.0
_MIN_RGB_CORR = 0.985
_MIN_AMBIGUITY_MAE_MARGIN = 6.0
_MIN_AMBIGUITY_RMS_MARGIN = 8.0


class CdnIdentityError(RuntimeError):
    """Base error for CDN gallery identity checks."""


class CdnUrlError(CdnIdentityError):
    """Raised when a URL violates the allowed Ozon CDN host or security rules."""


class CdnFetchError(CdnIdentityError):
    """Raised when retrieving a CDN image fails or exceeds configured limits."""


@dataclass(frozen=True)
class _DecodedImage:
    width: int
    height: int
    canonical: Image.Image
    canonical_size: tuple[int, int]


@dataclass(frozen=True)
class _DistanceMetrics:
    global_mae: float
    global_rms: float
    max_tile_mae: float
    max_tile_rms: float


def is_allowed_cdn_url(url: str) -> bool:
    """Allow only credential-free HTTPS URLs on the exact official Ozon gallery CDN host."""
    if not isinstance(url, str) or not url:
        return False
    if "\\" in url or any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in url):
        return False
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme != "https":
        return False
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return False
    if port is not None:
        return False
    if parsed.hostname != ALLOWED_CDN_HOST or parsed.netloc.lower() != ALLOWED_CDN_HOST:
        return False
    if not parsed.path.startswith("/") or len(parsed.path) <= 1:
        return False
    if parsed.fragment:
        return False
    return True


def _build_strict_https_opener() -> urllib.request.OpenerDirector:
    """Build a minimal HTTPS-only opener with no cookies, auth, non-HTTPS, or auto-redirect handlers."""
    opener = urllib.request.OpenerDirector()
    opener.add_handler(urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    opener.add_handler(urllib.request.HTTPDefaultErrorHandler())
    opener.add_handler(urllib.request.HTTPErrorProcessor())
    return opener


def _default_open_request(request: urllib.request.Request, timeout: float) -> Any:
    return _build_strict_https_opener().open(request, timeout=timeout)


def _response_status(response: Any) -> int | None:
    status = getattr(response, "status", None)
    if isinstance(status, int):
        return status
    getcode = getattr(response, "getcode", None)
    if callable(getcode):
        code = getcode()
        if isinstance(code, int):
            return code
    return None


def _parse_content_length(headers: Any) -> int | None:
    if headers is None or not hasattr(headers, "get"):
        return None
    raw = headers.get("Content-Length")
    if raw is None:
        return None
    try:
        value = int(str(raw).strip())
    except ValueError:
        return None
    return value if value >= 0 else None


def _read_bounded_body(response: Any, *, max_bytes: int) -> bytes:
    declared_length = _parse_content_length(getattr(response, "headers", None))
    if declared_length is not None and declared_length > max_bytes:
        raise CdnFetchError(f"CDN response Content-Length {declared_length} exceeds limit {max_bytes}.")
    chunks: list[bytes] = []
    total = 0
    while True:
        remaining = max_bytes - total
        chunk = response.read(min(_READ_CHUNK_SIZE, remaining + 1))
        if not chunk:
            break
        if not isinstance(chunk, (bytes, bytearray)):
            raise CdnFetchError("CDN response stream returned non-bytes data.")
        total += len(chunk)
        if total > max_bytes:
            raise CdnFetchError(f"CDN response body exceeds limit {max_bytes} bytes.")
        chunks.append(bytes(chunk))
    data = b"".join(chunks)
    if not data:
        raise CdnFetchError("CDN response body is empty.")
    return data


def fetch_cdn_image_bytes(
    url: str,
    *,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    opener: Callable[[urllib.request.Request, float], Any] | None = None,
) -> bytes:
    """Fetch image bytes from ir.ozone.ru with strict host, credential, redirect, and size bounds."""
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
        raise ValueError("timeout must be a positive number.")
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer.")
    if not isinstance(max_redirects, int) or isinstance(max_redirects, bool) or max_redirects < 0:
        raise ValueError("max_redirects must be a non-negative integer.")
    if not is_allowed_cdn_url(url):
        raise CdnUrlError(f"Disallowed CDN URL: {url!r}")

    open_request = opener or _default_open_request
    current_url = url

    for redirect_count in range(max_redirects + 1):
        request = urllib.request.Request(
            current_url,
            headers={
                "User-Agent": _USER_AGENT,
                "Accept": "image/*",
            },
            method="GET",
        )
        try:
            response = open_request(request, float(timeout))
        except urllib.error.HTTPError as exc:
            status = exc.code
            location = exc.headers.get("Location") if exc.headers is not None else None
            with contextlib.suppress(Exception):
                exc.close()
            if status in _REDIRECT_STATUS_CODES:
                if not location or redirect_count >= max_redirects:
                    raise CdnFetchError("CDN redirect limit exceeded or missing Location header.") from exc
                next_url = urljoin(current_url, str(location).strip())
                if not is_allowed_cdn_url(next_url):
                    raise CdnUrlError(f"Disallowed CDN redirect target: {next_url!r}") from exc
                current_url = next_url
                continue
            raise CdnFetchError(f"CDN HTTP error {status}.") from exc
        except (urllib.error.URLError, TimeoutError, ssl.SSLError, OSError) as exc:
            raise CdnFetchError(f"CDN transport error: {exc}") from exc

        with contextlib.closing(response):
            status = _response_status(response)
            if status in _REDIRECT_STATUS_CODES:
                headers = getattr(response, "headers", None)
                location = headers.get("Location") if headers is not None and hasattr(headers, "get") else None
                if not location or redirect_count >= max_redirects:
                    raise CdnFetchError("CDN redirect limit exceeded or missing Location header.")
                next_url = urljoin(current_url, str(location).strip())
                if not is_allowed_cdn_url(next_url):
                    raise CdnUrlError(f"Disallowed CDN redirect target: {next_url!r}")
                current_url = next_url
                continue
            if status is not None and status != 200:
                raise CdnFetchError(f"Unexpected CDN HTTP status {status}.")
            geturl = getattr(response, "geturl", None)
            if callable(geturl):
                final_url = geturl()
                if final_url and not is_allowed_cdn_url(str(final_url)):
                    raise CdnUrlError(f"Disallowed final CDN URL: {final_url!r}")
            return _read_bounded_body(response, max_bytes=max_bytes)

    raise CdnFetchError("CDN redirect limit exceeded.")


def _canonical_size(width: int, height: int) -> tuple[int, int]:
    scale = _CANONICAL_MAX_EDGE / max(width, height)
    target_w = max(_CANONICAL_MIN_EDGE, round((width * scale) / _TILE_GRID) * _TILE_GRID)
    target_h = max(_CANONICAL_MIN_EDGE, round((height * scale) / _TILE_GRID) * _TILE_GRID)
    return int(target_w), int(target_h)


def _flatten_to_rgb(image: Image.Image) -> Image.Image:
    if image.mode == "RGB":
        return image.copy()
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        canvas = Image.new("RGB", rgba.size, (255, 255, 255))
        canvas.paste(rgba, mask=rgba.getchannel("A"))
        return canvas
    return image.convert("RGB")


def _decode_image_bytes(
    raw_bytes: bytes,
    *,
    max_pixels: int,
    canonical_size: tuple[int, int] | None = None,
) -> _DecodedImage | None:
    if not raw_bytes:
        return None
    try:
        with Image.open(BytesIO(raw_bytes)) as opened:
            width, height = opened.size
            if width < _MIN_IMAGE_EDGE or height < _MIN_IMAGE_EDGE:
                return None
            if width * height > max_pixels:
                return None
            opened.load()
            image = ImageOps.exif_transpose(opened)
            if image.width < _MIN_IMAGE_EDGE or image.height < _MIN_IMAGE_EDGE:
                return None
            if image.width * image.height > max_pixels:
                return None
            rgb = _flatten_to_rgb(image)
    except (
        OSError,
        ValueError,
        SyntaxError,
        EOFError,
        UnidentifiedImageError,
        Image.DecompressionBombError,
    ):
        return None

    size = canonical_size or _canonical_size(rgb.width, rgb.height)
    canonical = rgb.resize(size, Image.Resampling.LANCZOS)
    return _DecodedImage(
        width=rgb.width,
        height=rgb.height,
        canonical=canonical,
        canonical_size=size,
    )


def _load_local_image(path: str | Path, *, max_pixels: int) -> _DecodedImage | None:
    try:
        resolved = Path(path).resolve()
        if not resolved.is_file():
            return None
        raw = resolved.read_bytes()
    except OSError:
        return None
    return _decode_image_bytes(raw, max_pixels=max_pixels)


def _aspect_ratios_compatible(a: _DecodedImage, b: _DecodedImage) -> bool:
    ratio_a = a.width / a.height
    ratio_b = b.width / b.height
    return abs(ratio_a - ratio_b) / max(ratio_a, ratio_b) <= _MAX_ASPECT_RATIO_DELTA


def _compare_canonical(left: Image.Image, right: Image.Image) -> _DistanceMetrics:
    if left.size != right.size:
        right = right.resize(left.size, Image.Resampling.LANCZOS)
    diff = ImageChops.difference(left, right)
    global_stat = ImageStat.Stat(diff)
    global_mae = sum(global_stat.mean) / 3.0
    global_rms = math.sqrt(sum(v * v for v in global_stat.rms) / 3.0)

    tile_w = left.width // _TILE_GRID
    tile_h = left.height // _TILE_GRID
    max_tile_mae = 0.0
    max_tile_rms = 0.0
    for row in range(_TILE_GRID):
        for col in range(_TILE_GRID):
            box = (col * tile_w, row * tile_h, (col + 1) * tile_w, (row + 1) * tile_h)
            tile_stat = ImageStat.Stat(diff.crop(box))
            tile_mae = sum(tile_stat.mean) / 3.0
            tile_rms = math.sqrt(sum(v * v for v in tile_stat.rms) / 3.0)
            if tile_mae > max_tile_mae:
                max_tile_mae = tile_mae
            if tile_rms > max_tile_rms:
                max_tile_rms = tile_rms

    return _DistanceMetrics(
        global_mae=global_mae,
        global_rms=global_rms,
        max_tile_mae=max_tile_mae,
        max_tile_rms=max_tile_rms,
    )


def _rgb_correlation(left: Image.Image, right: Image.Image) -> tuple[float, float, float]:
    if left.size != right.size:
        right = right.resize(left.size, Image.Resampling.LANCZOS)
    bytes_left = left.tobytes()
    bytes_right = right.tobytes()
    count = len(bytes_left)
    if count == 0 or count != len(bytes_right):
        return 0.0, 0.0, 0.0
    mean_left = sum(bytes_left) / count
    mean_right = sum(bytes_right) / count
    var_left = 0.0
    var_right = 0.0
    covariance = 0.0
    for x, y in zip(bytes_left, bytes_right):
        dx = x - mean_left
        dy = y - mean_right
        var_left += dx * dx
        var_right += dy * dy
        covariance += dx * dy
    std_left = math.sqrt(var_left / count)
    std_right = math.sqrt(var_right / count)
    if std_left <= 0.0 or std_right <= 0.0:
        return std_left, std_right, 0.0
    return std_left, std_right, covariance / math.sqrt(var_left * var_right)


def _matches_target(cdn_image: _DecodedImage, target: _DecodedImage) -> _DistanceMetrics | None:
    if not _aspect_ratios_compatible(cdn_image, target):
        return None
    metrics = _compare_canonical(target.canonical, cdn_image.canonical)
    if (
        metrics.global_mae > _MAX_GLOBAL_MAE
        or metrics.global_rms > _MAX_GLOBAL_RMS
        or metrics.max_tile_mae > _MAX_TILE_MAE
        or metrics.max_tile_rms > _MAX_TILE_RMS
    ):
        return None
    std_target, std_cdn, corr = _rgb_correlation(target.canonical, cdn_image.canonical)
    if std_target < _MIN_RGB_STD or std_cdn < _MIN_RGB_STD or corr < _MIN_RGB_CORR:
        return None
    return metrics


def _is_clearly_distinct_from_other(
    cdn_image: _DecodedImage,
    target_metrics: _DistanceMetrics,
    other: _DecodedImage,
) -> bool:
    if not _aspect_ratios_compatible(cdn_image, other):
        return True
    other_metrics = _compare_canonical(other.canonical, cdn_image.canonical)
    mae_margin = other_metrics.global_mae - target_metrics.global_mae
    rms_margin = other_metrics.global_rms - target_metrics.global_rms
    return (
        mae_margin >= _MIN_AMBIGUITY_MAE_MARGIN
        and rms_margin >= _MIN_AMBIGUITY_RMS_MARGIN
    )


def _validate_sequence(value: Any, name: str) -> list[Any]:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        raise TypeError(f"{name} must be a sequence, not {type(value).__name__}.")
    return list(value)


def verify_cdn_gallery(
    current_urls: Sequence[str],
    source_paths: Sequence[str | Path],
    *,
    reference_paths: Sequence[str | Path] | None = None,
    fetch_bytes: Callable[[str], bytes] | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_pixels: int = DEFAULT_MAX_PIXELS,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
) -> list[bool]:
    """Verify aligned CDN gallery URLs per slot against real local source files.

    Callers may pass only the unmatched subset as aligned ``(current_urls, source_paths)``
    sequences to restrict network retrieval, and may optionally pass the full local gallery
    as ``reference_paths`` to preserve cross-slot ambiguity rejection without fetching
    already-matched URLs.
    """
    urls = _validate_sequence(current_urls, "current_urls")
    sources = _validate_sequence(source_paths, "source_paths")
    if len(urls) != len(sources):
        raise ValueError("current_urls and source_paths must have the same length.")
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
        raise ValueError("timeout must be a positive number.")
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer.")
    if not isinstance(max_pixels, int) or isinstance(max_pixels, bool) or max_pixels <= 0:
        raise ValueError("max_pixels must be a positive integer.")
    if not isinstance(max_redirects, int) or isinstance(max_redirects, bool) or max_redirects < 0:
        raise ValueError("max_redirects must be a non-negative integer.")
    if not urls:
        return []

    refs_input = (
        sources
        if reference_paths is None
        else _validate_sequence(reference_paths, "reference_paths")
    )

    decoded_cache: dict[Path, _DecodedImage | None] = {}

    def load_cached(raw_path: str | Path) -> tuple[Path | None, _DecodedImage | None]:
        try:
            resolved = Path(raw_path).resolve()
        except (OSError, TypeError, ValueError):
            return None, None
        if resolved not in decoded_cache:
            decoded_cache[resolved] = _load_local_image(resolved, max_pixels=max_pixels)
        return resolved, decoded_cache[resolved]

    source_entries = [load_cached(path) for path in sources]
    ref_entries = source_entries if reference_paths is None else [load_cached(path) for path in refs_input]

    def retrieve(url: str) -> bytes:
        if fetch_bytes is not None:
            data = fetch_bytes(url)
            if not isinstance(data, (bytes, bytearray)):
                raise CdnFetchError("Injected fetch_bytes must return bytes.")
            if len(data) == 0 or len(data) > max_bytes:
                raise CdnFetchError("Injected CDN image bytes are empty or exceed max_bytes.")
            return bytes(data)
        return fetch_cdn_image_bytes(
            url,
            timeout=timeout,
            max_bytes=max_bytes,
            max_redirects=max_redirects,
        )

    results: list[bool] = []
    for index, (url, (source_resolved, target_image)) in enumerate(zip(urls, source_entries)):
        if target_image is None or not is_allowed_cdn_url(url):
            results.append(False)
            continue
        try:
            raw_cdn = retrieve(url)
        except Exception:
            results.append(False)
            continue
        cdn_image = _decode_image_bytes(
            raw_cdn,
            max_pixels=max_pixels,
            canonical_size=target_image.canonical_size,
        )
        if cdn_image is None:
            results.append(False)
            continue
        target_metrics = _matches_target(cdn_image, target_image)
        if target_metrics is None:
            results.append(False)
            continue

        ambiguous = False
        skipped_self = False
        for ref_index, (ref_resolved, ref_image) in enumerate(ref_entries):
            if reference_paths is None:
                if ref_index == index:
                    continue
            elif not skipped_self and source_resolved is not None and ref_resolved == source_resolved:
                skipped_self = True
                continue
            if ref_image is None:
                continue
            if not _is_clearly_distinct_from_other(cdn_image, target_metrics, ref_image):
                ambiguous = True
                break

        results.append(not ambiguous)
    return results
