from __future__ import annotations

from io import BytesIO
from pathlib import Path
import urllib.error
import urllib.request

from PIL import Image, ImageDraw
import pytest

from ozon_v2.images.cdn_identity import (
    ALLOWED_CDN_HOST,
    CdnFetchError,
    CdnUrlError,
    _build_strict_https_opener,
    fetch_cdn_image_bytes,
    is_allowed_cdn_url,
    verify_cdn_gallery,
)


def _create_slot_fixture(path: Path, slot_index: int, *, size: tuple[int, int] = (384, 512)) -> Path:
    """Create a realistic, visually distinct 3:4 product-card fixture on disk."""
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

    # Distinct background bands so each slot has rich global and regional structure.
    band_count = 8
    band_h = height // band_count
    for idx in range(band_count):
        shift = (idx - 3) * 10
        color = (
            max(0, min(255, bg[0] + shift * (1 if slot_index % 2 == 0 else -1))),
            max(0, min(255, bg[1] - shift)),
            max(0, min(255, bg[2] + (shift // 2))),
        )
        draw.rectangle((0, idx * band_h, width, (idx + 1) * band_h), fill=color)

    # Distinct hero layout geometry per slot.
    if slot_index % 4 == 0:
        draw.rounded_rectangle(
            (int(width * 0.16), int(height * 0.24), int(width * 0.84), int(height * 0.78)),
            radius=28,
            fill=primary,
            outline=(22, 24, 28),
            width=4,
        )
        draw.ellipse(
            (int(width * 0.56), int(height * 0.62), int(width * 0.90), int(height * 0.88)),
            fill=accent,
            outline=(255, 255, 255),
            width=4,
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
            width=5,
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
            width=4,
        )
        draw.rectangle(
            (int(width * 0.52), int(height * 0.28), int(width * 0.90), int(height * 0.84)),
            fill=accent,
            outline=(255, 255, 255),
            width=4,
        )

    # Infographic-like header bars whose position varies per slot.
    header_y = int(height * 0.04) if slot_index < 4 else int(height * 0.84)
    for bar in range(3):
        left = int(width * (0.08 + 0.04 * bar))
        right = int(width * (0.86 - 0.08 * ((bar + slot_index) % 3)))
        top = header_y + bar * 18
        draw.rectangle((left, top, right, top + 10), fill=(26, 26, 30))

    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format="PNG")
    return path


def _encode_variant(
    source_path: Path,
    *,
    fmt: str = "JPEG",
    size: tuple[int, int] | None = None,
    quality: int = 80,
    resample: Image.Resampling = Image.Resampling.LANCZOS,
) -> bytes:
    with Image.open(source_path) as source:
        image = source.convert("RGB")
        if size is not None:
            image = image.resize(size, resample)
        buffer = BytesIO()
        save_kwargs = {"format": fmt}
        if fmt in {"JPEG", "WEBP"}:
            save_kwargs["quality"] = quality
        image.save(buffer, **save_kwargs)
        return buffer.getvalue()


class _FakeResponse:
    def __init__(
        self,
        body: bytes,
        *,
        status: int = 200,
        headers: dict[str, str] | None = None,
        url: str = f"https://{ALLOWED_CDN_HOST}/s3/multimedia-1/ok.jpg",
    ) -> None:
        self._stream = BytesIO(body)
        self.status = status
        self.headers = headers or {}
        self._url = url
        self.closed = False
        self.bytes_read = 0

    def read(self, amt: int = -1) -> bytes:
        chunk = self._stream.read(amt)
        self.bytes_read += len(chunk)
        return chunk

    def geturl(self) -> str:
        return self._url

    def close(self) -> None:
        self.closed = True


def test_accepts_jpeg_resize_and_reencode_of_actual_fixture(tmp_path: Path) -> None:
    sources = [_create_slot_fixture(tmp_path / f"slot_{idx:02d}.png", idx, size=(720, 960)) for idx in range(8)]
    urls = [f"https://{ALLOWED_CDN_HOST}/s3/multimedia-1-u/c1000/slot_{idx:02d}.jpg" for idx in range(8)]

    variants = {
        urls[0]: _encode_variant(sources[0], fmt="JPEG", size=(600, 800), quality=82),
        urls[1]: _encode_variant(sources[1], fmt="JPEG", size=(375, 500), quality=75, resample=Image.Resampling.BILINEAR),
        urls[2]: _encode_variant(sources[2], fmt="JPEG", size=(1000, 1333), quality=85),
        urls[3]: _encode_variant(sources[3], fmt="WEBP", size=(540, 720), quality=80),
        urls[4]: sources[4].read_bytes(),  # exact lossless PNG match
        urls[5]: _encode_variant(sources[5], fmt="JPEG", size=(450, 600), quality=72),
        urls[6]: _encode_variant(sources[6], fmt="JPEG", size=(720, 960), quality=78),
        urls[7]: _encode_variant(sources[7], fmt="JPEG", size=(900, 1200), quality=88),
    }
    fetched: list[str] = []

    def fake_fetch(url: str) -> bytes:
        fetched.append(url)
        return variants[url]

    result = verify_cdn_gallery(urls, sources, fetch_bytes=fake_fetch)

    assert result == [True] * 8
    assert fetched == urls


def test_restricts_retrieval_to_unmatched_subset_as_aligned_sequences(tmp_path: Path) -> None:
    sources = [_create_slot_fixture(tmp_path / f"slot_{idx:02d}.png", idx) for idx in range(8)]
    # Only slot 3 returned a rewritten Ozon CDN URL; caller passes only the unmatched subset.
    unmatched_url = f"https://{ALLOWED_CDN_HOST}/s3/multimedia-1-u/rewritten-slot-03.jpg"
    payload = _encode_variant(sources[3], fmt="JPEG", size=(600, 800), quality=80)
    fetched: list[str] = []

    def fake_fetch(url: str) -> bytes:
        fetched.append(url)
        return payload

    matches = verify_cdn_gallery(
        [unmatched_url],
        [sources[3]],
        reference_paths=sources,
        fetch_bytes=fake_fetch,
    )

    assert matches == [True]
    assert fetched == [unmatched_url]

    # Same single-slot subset, but CDN serves a different slot's image -> rejected.
    wrong_payload = _encode_variant(sources[5], fmt="JPEG", size=(600, 800), quality=80)
    assert verify_cdn_gallery(
        [unmatched_url],
        [sources[3]],
        reference_paths=sources,
        fetch_bytes=lambda _: wrong_payload,
    ) == [False]


def test_rejects_wrong_image_local_edit_crop_and_flip(tmp_path: Path) -> None:
    slot0 = _create_slot_fixture(tmp_path / "slot_00.png", 0, size=(720, 960))
    slot1 = _create_slot_fixture(tmp_path / "slot_01.png", 1, size=(720, 960))

    with Image.open(slot0) as original:
        # Localized edit: repaint the accent circle from orange-red to bright green.
        edited = original.copy()
        ImageDraw.Draw(edited).ellipse(
            (int(720 * 0.56), int(960 * 0.62), int(720 * 0.90), int(960 * 0.88)),
            fill=(30, 200, 70),
            outline=(255, 255, 255),
            width=4,
        )
        buf_edited = BytesIO()
        edited.save(buf_edited, format="JPEG", quality=85)

        cropped = original.crop((45, 60, 675, 900)).resize((720, 960), Image.Resampling.LANCZOS)
        buf_cropped = BytesIO()
        cropped.save(buf_cropped, format="JPEG", quality=85)

        flipped = original.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        buf_flipped = BytesIO()
        flipped.save(buf_flipped, format="JPEG", quality=85)

        wrong_aspect = original.resize((640, 640), Image.Resampling.LANCZOS)
        buf_aspect = BytesIO()
        wrong_aspect.save(buf_aspect, format="JPEG", quality=85)

    cases = [
        ("different_slot", _encode_variant(slot1, fmt="JPEG", size=(600, 800), quality=82)),
        ("local_edit", buf_edited.getvalue()),
        ("cropped", buf_cropped.getvalue()),
        ("flipped", buf_flipped.getvalue()),
        ("wrong_aspect", buf_aspect.getvalue()),
    ]
    for name, payload in cases:
        url = f"https://{ALLOWED_CDN_HOST}/s3/multimedia-1/{name}.jpg"
        assert verify_cdn_gallery([url], [slot0], fetch_bytes=lambda _u, b=payload: b) == [False], name


def test_rejects_mismatched_order_across_gallery(tmp_path: Path) -> None:
    sources = [_create_slot_fixture(tmp_path / f"slot_{idx:02d}.png", idx) for idx in range(4)]
    urls = [f"https://{ALLOWED_CDN_HOST}/s3/multimedia-1/slot_{idx:02d}.jpg" for idx in range(4)]
    # Slot 0 and slot 1 are swapped in CDN readback; slots 2 and 3 match their own positions.
    payloads = {
        urls[0]: _encode_variant(sources[1], fmt="JPEG", size=(300, 400), quality=80),
        urls[1]: _encode_variant(sources[0], fmt="JPEG", size=(300, 400), quality=80),
        urls[2]: _encode_variant(sources[2], fmt="JPEG", size=(300, 400), quality=80),
        urls[3]: _encode_variant(sources[3], fmt="JPEG", size=(300, 400), quality=80),
    }

    result = verify_cdn_gallery(urls, sources, fetch_bytes=lambda u: payloads[u])
    assert result == [False, False, True, True]


def test_rejects_ambiguous_near_duplicate_and_blank_images(tmp_path: Path) -> None:
    base = _create_slot_fixture(tmp_path / "slot_00.png", 0)
    near_dup = tmp_path / "slot_01_near_dup.png"
    with Image.open(base) as img:
        shifted = img.point(lambda p: min(255, p + 4))
        shifted.save(near_dup, format="PNG")

    u0 = f"https://{ALLOWED_CDN_HOST}/s3/multimedia-1/base.jpg"
    u1 = f"https://{ALLOWED_CDN_HOST}/s3/multimedia-1/near_dup.jpg"
    payloads = {
        u0: _encode_variant(base, fmt="JPEG", size=(300, 400), quality=82),
        u1: _encode_variant(near_dup, fmt="JPEG", size=(300, 400), quality=82),
    }

    # Ambiguous near-duplicate pair in the gallery -> both slots rejected.
    assert verify_cdn_gallery([u0, u1], [base, near_dup], fetch_bytes=lambda u: payloads[u]) == [False, False]

    # Single unmatched slot checked against reference_paths containing a near-duplicate -> rejected.
    assert verify_cdn_gallery(
        [u0],
        [base],
        reference_paths=[base, near_dup],
        fetch_bytes=lambda u: payloads[u],
    ) == [False]

    # Duplicate identical local files in two slots -> rejected as ambiguous.
    assert verify_cdn_gallery([u0, u1], [base, base], fetch_bytes=lambda _u: payloads[u0]) == [False, False]

    # Flat/blank low-information image -> rejected as uncertain.
    blank = tmp_path / "blank.png"
    Image.new("RGB", (384, 512), (240, 240, 240)).save(blank, format="PNG")
    blank_url = f"https://{ALLOWED_CDN_HOST}/s3/multimedia-1/blank.jpg"
    blank_jpeg = _encode_variant(blank, fmt="JPEG", quality=85)
    assert verify_cdn_gallery([blank_url], [blank], fetch_bytes=lambda _u: blank_jpeg) == [False]


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "not-a-url",
        f"http://{ALLOWED_CDN_HOST}/s3/multimedia-1/slot.jpg",
        "https://cdn.ozone.ru/s3/multimedia-1/slot.jpg",
        f"https://sub.{ALLOWED_CDN_HOST}/s3/multimedia-1/slot.jpg",
        f"https://{ALLOWED_CDN_HOST}.evil.example/s3/multimedia-1/slot.jpg",
        f"https://evil-{ALLOWED_CDN_HOST}/s3/multimedia-1/slot.jpg",
        f"https://{ALLOWED_CDN_HOST}./s3/multimedia-1/slot.jpg",
        f"https://{ALLOWED_CDN_HOST}:443/s3/multimedia-1/slot.jpg",
        f"https://{ALLOWED_CDN_HOST}:8443/s3/multimedia-1/slot.jpg",
        f"https://user:pass@{ALLOWED_CDN_HOST}/s3/multimedia-1/slot.jpg",
        f"https://token@{ALLOWED_CDN_HOST}/s3/multimedia-1/slot.jpg",
        f"https://{ALLOWED_CDN_HOST}@evil.example/s3/multimedia-1/slot.jpg",
        f"https://{ALLOWED_CDN_HOST}\\@evil.example/s3/slot.jpg",
        f"https://{ALLOWED_CDN_HOST}/",
        f"https://{ALLOWED_CDN_HOST}",
        f"https://{ALLOWED_CDN_HOST}/s3/slot.jpg#fragment",
        f" https://{ALLOWED_CDN_HOST}/s3/slot.jpg",
        f"https://{ALLOWED_CDN_HOST}/s3/slot.jpg\r\nX-Injected: 1",
        "file:///etc/passwd",
        "data:image/png;base64,iVBORw0KGgo=",
    ],
)
def test_rejects_invalid_hosts_schemes_and_credentials_without_fetching(tmp_path: Path, bad_url: str) -> None:
    assert not is_allowed_cdn_url(bad_url)
    slot0 = _create_slot_fixture(tmp_path / "slot_00.png", 0)
    called = False

    def should_not_fetch(url: str) -> bytes:
        nonlocal called
        called = True
        raise AssertionError(f"Must not fetch disallowed URL: {url}")

    assert verify_cdn_gallery([bad_url], [slot0], fetch_bytes=should_not_fetch) == [False]
    assert not called


def test_rejects_corrupt_truncated_oversized_and_pixel_bomb_images(tmp_path: Path) -> None:
    slot0 = _create_slot_fixture(tmp_path / "slot_00.png", 0)
    valid_jpeg = _encode_variant(slot0, fmt="JPEG", quality=85)
    truncated_jpeg = valid_jpeg[: len(valid_jpeg) // 3]
    html_error = b"<html><body>502 Bad Gateway</body></html>"
    garbage = b"\x00\xff\x13\x37not-an-image-at-all"

    url = f"https://{ALLOWED_CDN_HOST}/s3/multimedia-1/slot_00.jpg"
    for payload in (b"", garbage, html_error, truncated_jpeg):
        assert verify_cdn_gallery([url], [slot0], fetch_bytes=lambda _u, b=payload: b) == [False]

    # Exceeds max_bytes limit via injected fetch_bytes.
    assert verify_cdn_gallery(
        [url],
        [slot0],
        fetch_bytes=lambda _u: valid_jpeg,
        max_bytes=max(1, len(valid_jpeg) - 1),
    ) == [False]

    # Exceeds max_pixels limit before full decode.
    assert verify_cdn_gallery(
        [url],
        [slot0],
        fetch_bytes=lambda _u: valid_jpeg,
        max_pixels=10_000,
    ) == [False]

    # Transport / runtime exception from fetcher returns False instead of crashing.
    def failing_fetch(_url: str) -> bytes:
        raise TimeoutError("simulated timeout")

    assert verify_cdn_gallery([url], [slot0], fetch_bytes=failing_fetch) == [False]

    # Missing or corrupt local source file returns False.
    missing = tmp_path / "missing.png"
    corrupt_local = tmp_path / "corrupt_local.png"
    corrupt_local.write_bytes(b"corrupt")
    assert verify_cdn_gallery(
        [url, url],
        [missing, corrupt_local],
        fetch_bytes=lambda _u: valid_jpeg,
    ) == [False, False]


def test_fetch_cdn_image_bytes_enforces_redirects_size_and_no_credentials(tmp_path: Path) -> None:
    slot0 = _create_slot_fixture(tmp_path / "slot_00.png", 0)
    jpeg_bytes = _encode_variant(slot0, fmt="JPEG", quality=80)
    start_url = f"https://{ALLOWED_CDN_HOST}/s3/multimedia-1/original.jpg"
    seen_requests: list[tuple[str, float, dict[str, str], str]] = []

    # Valid relative redirect on ir.ozone.ru succeeds and sends no credentials.
    def opener_same_host_redirect(req: urllib.request.Request, timeout: float) -> _FakeResponse:
        headers = {k.lower(): v for k, v in req.header_items()}
        seen_requests.append((req.full_url, timeout, headers, req.get_method()))
        if req.full_url == start_url:
            raise urllib.error.HTTPError(
                req.full_url,
                302,
                "Found",
                {"Location": "/s3/multimedia-1/final.jpg"},
                BytesIO(b""),
            )
        return _FakeResponse(
            jpeg_bytes,
            status=200,
            headers={"Content-Length": str(len(jpeg_bytes))},
            url=req.full_url,
        )

    fetched = fetch_cdn_image_bytes(start_url, timeout=4.5, opener=opener_same_host_redirect)
    assert fetched == jpeg_bytes
    assert len(seen_requests) == 2
    assert seen_requests[1][0] == f"https://{ALLOWED_CDN_HOST}/s3/multimedia-1/final.jpg"
    for _url, timeout_val, headers, method in seen_requests:
        assert timeout_val == 4.5
        assert method == "GET"
        for forbidden in ("authorization", "cookie", "client-id", "api-key"):
            assert forbidden not in headers

    # Redirect to arbitrary host, HTTP downgrade, or credentialed URL is blocked immediately.
    for evil_target in (
        "https://evil.example/steal.jpg",
        f"http://{ALLOWED_CDN_HOST}/s3/downgrade.jpg",
        f"https://user:pass@{ALLOWED_CDN_HOST}/s3/creds.jpg",
    ):
        calls = 0

        def opener_evil_redirect(req: urllib.request.Request, _timeout: float, target: str = evil_target) -> _FakeResponse:
            nonlocal calls
            calls += 1
            raise urllib.error.HTTPError(req.full_url, 302, "Found", {"Location": target}, BytesIO(b""))

        with pytest.raises(CdnUrlError):
            fetch_cdn_image_bytes(start_url, opener=opener_evil_redirect)
        assert calls == 1

    # Redirect loop exceeding max_redirects fails.
    def opener_loop(req: urllib.request.Request, _timeout: float) -> _FakeResponse:
        raise urllib.error.HTTPError(
            req.full_url,
            302,
            "Found",
            {"Location": "/s3/multimedia-1/original.jpg"},
            BytesIO(b""),
        )

    with pytest.raises(CdnFetchError):
        fetch_cdn_image_bytes(start_url, max_redirects=2, opener=opener_loop)

    # Declared Content-Length exceeding max_bytes fails before reading body.
    oversized_response = _FakeResponse(
        b"x" * 2048,
        headers={"Content-Length": "2048"},
        url=start_url,
    )
    with pytest.raises(CdnFetchError):
        fetch_cdn_image_bytes(start_url, max_bytes=1024, opener=lambda _r, _t: oversized_response)
    assert oversized_response.bytes_read == 0
    assert oversized_response.closed

    # Streaming body without Content-Length stops reading once max_bytes is exceeded.
    streaming_response = _FakeResponse(b"x" * 200_000, headers={}, url=start_url)
    with pytest.raises(CdnFetchError):
        fetch_cdn_image_bytes(start_url, max_bytes=1024, opener=lambda _r, _t: streaming_response)
    assert streaming_response.bytes_read <= 1025
    assert streaming_response.closed


def test_strict_https_opener_has_no_http_file_cookie_auth_or_auto_redirect_handlers() -> None:
    opener = _build_strict_https_opener()
    handler_names = {type(handler).__name__ for handler in opener.handlers}
    assert handler_names == {"HTTPSHandler", "HTTPDefaultErrorHandler", "HTTPErrorProcessor"}
    assert list(opener.handle_open.keys()) == ["https"]


def test_argument_validation_and_empty_subset(tmp_path: Path) -> None:
    slot0 = _create_slot_fixture(tmp_path / "slot_00.png", 0)
    assert verify_cdn_gallery([], [], fetch_bytes=lambda _u: b"") == []

    with pytest.raises(ValueError):
        verify_cdn_gallery([f"https://{ALLOWED_CDN_HOST}/s3/a.jpg"], [slot0, slot0])

    with pytest.raises(TypeError):
        verify_cdn_gallery(f"https://{ALLOWED_CDN_HOST}/s3/a.jpg", [slot0])  # type: ignore[arg-type]

    with pytest.raises(ValueError):
        verify_cdn_gallery([f"https://{ALLOWED_CDN_HOST}/s3/a.jpg"], [slot0], timeout=0)

    with pytest.raises(ValueError):
        verify_cdn_gallery([f"https://{ALLOWED_CDN_HOST}/s3/a.jpg"], [slot0], max_bytes=0)

    with pytest.raises(ValueError):
        verify_cdn_gallery([f"https://{ALLOWED_CDN_HOST}/s3/a.jpg"], [slot0], max_pixels=0)
