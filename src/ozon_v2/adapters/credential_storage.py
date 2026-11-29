from __future__ import annotations

import base64
import binascii
import hmac
import json
import os
import stat
import uuid
from functools import cache
from pathlib import Path
from typing import Any


API_KEY_FIELD = "api_key"
API_KEY_DPAPI_FIELD = "api_key_dpapi"
CRYPTPROTECT_UI_FORBIDDEN = 0x01
POSIX_CREDENTIAL_FILE_MODE = 0o600

class CredentialStorageError(RuntimeError):
    """Raised when credential encryption, decryption, or storage fails."""


def is_windows_platform() -> bool:
    return os.name == "nt"


@cache
def _dpapi():
    import ctypes
    from ctypes import wintypes

    class DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.c_void_p)]

    try:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    except (AttributeError, OSError) as exc:
        raise CredentialStorageError("Windows DPAPI is unavailable.") from exc
    blob = ctypes.POINTER(DataBlob)
    options = [blob, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, blob]
    crypt32.CryptProtectData.argtypes = [blob, wintypes.LPCWSTR, *options]
    crypt32.CryptUnprotectData.argtypes = [blob, ctypes.POINTER(wintypes.LPWSTR), *options]
    crypt32.CryptProtectData.restype = crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel.LocalFree.restype = wintypes.HLOCAL
    return DataBlob, crypt32, kernel.LocalFree


def _dpapi_transform(value: bytes, *, encrypt: bool) -> bytes:
    import ctypes

    data_blob, crypt32, local_free = _dpapi()
    transform = crypt32.CryptProtectData if encrypt else crypt32.CryptUnprotectData
    buffer = ctypes.create_string_buffer(value)
    source = data_blob(len(value), ctypes.addressof(buffer))
    result = data_blob()
    try:
        if not transform(
            ctypes.byref(source), None, None, None, None,
            CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(result),
        ):
            raise CredentialStorageError(f"Windows DPAPI failed (winerror={ctypes.get_last_error()}).")
        if not result.pbData or not result.cbData:
            raise CredentialStorageError("Windows DPAPI returned an empty credential.")
        return ctypes.string_at(result.pbData, result.cbData)
    finally:
        if encrypt:
            ctypes.memset(ctypes.addressof(buffer), 0, len(value))
        if result.pbData:
            if not encrypt:
                ctypes.memset(result.pbData, 0, result.cbData)
            local_free(result.pbData)


def protect_text(plaintext: str) -> str:
    if not isinstance(plaintext, str):
        raise CredentialStorageError("Secret value must be a string.")
    encrypted = _dpapi_transform(plaintext.encode("utf-8"), encrypt=True)
    return base64.b64encode(encrypted).decode("ascii")


def unprotect_text(encoded_ciphertext: str) -> str:
    if not isinstance(encoded_ciphertext, str) or not encoded_ciphertext.strip():
        raise CredentialStorageError("Encrypted API key is missing or malformed.")
    try:
        ciphertext = base64.b64decode(
            encoded_ciphertext.encode("ascii"),
            validate=True,
        )
    except (UnicodeEncodeError, binascii.Error, ValueError):
        raise CredentialStorageError(
            "Encrypted API key is not valid base64."
        ) from None
    if not ciphertext:
        raise CredentialStorageError("Encrypted API key payload is empty.")
    decrypted = _dpapi_transform(ciphertext, encrypt=False)
    try:
        return decrypted.decode("utf-8")
    except UnicodeDecodeError:
        raise CredentialStorageError(
            "Decrypted API key is not valid UTF-8."
        ) from None


def encode_credentials_payload(
    payload: dict[str, Any],
    *,
    verify_roundtrip: bool = False,
) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise CredentialStorageError("Credentials payload must be a JSON object.")
    result = dict(payload)
    raw_api_key = result.get(API_KEY_FIELD)
    if raw_api_key is None:
        api_key = ""
    elif isinstance(raw_api_key, str):
        api_key = raw_api_key
    else:
        raise CredentialStorageError("API key must be a string.")

    result.pop(API_KEY_DPAPI_FIELD, None)
    if not api_key:
        result[API_KEY_FIELD] = ""
        return result

    if is_windows_platform():
        encrypted = protect_text(api_key)
        if verify_roundtrip:
            verified = unprotect_text(encrypted)
            if not hmac.compare_digest(verified.encode("utf-8"), api_key.encode("utf-8")):
                raise CredentialStorageError(
                    "Windows DPAPI round-trip verification failed."
                )
        result.pop(API_KEY_FIELD, None)
        result[API_KEY_DPAPI_FIELD] = encrypted
        return result

    result[API_KEY_FIELD] = api_key
    return result


def decode_credentials_payload(payload: Any) -> tuple[dict[str, Any], bool]:
    if not isinstance(payload, dict):
        raise CredentialStorageError("Credentials file must contain a JSON object.")
    result = dict(payload)
    has_encrypted = API_KEY_DPAPI_FIELD in result
    raw_plaintext = result.get(API_KEY_FIELD)

    if has_encrypted:
        if raw_plaintext not in (None, ""):
            raise CredentialStorageError(
                "Credentials file contains conflicting encrypted and plaintext API key fields."
            )
        if not is_windows_platform():
            raise CredentialStorageError(
                "Encrypted Windows DPAPI credentials cannot be decrypted on this platform."
            )
        encrypted_value = result.pop(API_KEY_DPAPI_FIELD)
        result[API_KEY_FIELD] = unprotect_text(encrypted_value)
        return result, False

    if raw_plaintext is None:
        result[API_KEY_FIELD] = ""
        return result, False
    if not isinstance(raw_plaintext, str):
        raise CredentialStorageError(
            "Credentials file contains an invalid API key value."
        )
    if raw_plaintext == "":
        return result, False

    return result, is_windows_platform()


def restrict_posix_file_permissions(path: Path) -> None:
    if is_windows_platform():
        return
    try:
        current_mode = stat.S_IMODE(path.stat().st_mode)
        if current_mode != POSIX_CREDENTIAL_FILE_MODE:
            os.chmod(path, POSIX_CREDENTIAL_FILE_MODE)
    except OSError as exc:
        raise CredentialStorageError("Cannot restrict credentials file permissions.") from exc


def write_private_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    fd = -1
    try:
        fd = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            POSIX_CREDENTIAL_FILE_MODE,
        )
        if hasattr(os, "fchmod"):
            os.fchmod(fd, POSIX_CREDENTIAL_FILE_MODE)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        if fd >= 0:
            os.close(fd)
        temporary.unlink(missing_ok=True)
