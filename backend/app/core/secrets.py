"""Authenticated encryption and redaction helpers for queued sensitive job parameters."""

from __future__ import annotations

import base64
import os
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.config import Settings
from app.core.constants import ErrorCode, SENSITIVE_PARAMETER_KEYS
from app.core.exceptions import ProcessingError

_ENC_MARKER = "__enc__"
_ENC_VERSION = "aes256gcm_v1"
_NONCE_BYTES = 12
_HKDF_SALT = b"utility-workspace-job-secrets-salt-v1"
_HKDF_INFO = b"utility-workspace-job-parameter-aes256gcm-v1"


def _derive_job_secret_key(settings: Settings) -> bytes:
    raw_secret = settings.job_secret_encryption_key or settings.session_secret_key
    if not raw_secret:
        raise ProcessingError(
            "Sensitive job parameter key material is unavailable.",
            code=ErrorCode.INTERNAL_ERROR,
        )
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_HKDF_SALT,
        info=_HKDF_INFO,
    )
    return hkdf.derive(raw_secret.encode("utf-8"))


def _build_aad(session_id: str, operation: str, key: str) -> bytes:
    return f"{session_id}:{operation}:{key}".encode("utf-8")


def _is_encrypted_envelope(value: Any) -> bool:
    return isinstance(value, dict) and _ENC_MARKER in value


def protect_sensitive_parameters(
    params: dict[str, Any],
    *,
    settings: Settings,
    session_id: str,
    operation: str,
    sensitive_keys: frozenset[str] = SENSITIVE_PARAMETER_KEYS,
) -> dict[str, Any]:
    """Encrypt non-empty sensitive parameter strings with AES-256-GCM bound to session/operation/key AAD."""
    if not params:
        return {}

    protected = dict(params)
    needs_encryption = any(
        key in protected
        and isinstance(protected[key], str)
        and protected[key] != ""
        and protected[key] != "***"
        for key in sensitive_keys
    )
    if not needs_encryption:
        return protected

    aesgcm = AESGCM(_derive_job_secret_key(settings))
    for key in sensitive_keys:
        if key not in protected:
            continue
        value = protected[key]
        if _is_encrypted_envelope(value) or value == "" or value is None or value == "***":
            continue
        if not isinstance(value, str):
            value = str(value)
        nonce = os.urandom(_NONCE_BYTES)
        aad = _build_aad(session_id, operation, key)
        ciphertext = aesgcm.encrypt(nonce, value.encode("utf-8"), aad)
        protected[key] = {
            _ENC_MARKER: _ENC_VERSION,
            "ct": base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii"),
        }
    return protected


def unprotect_sensitive_parameters(
    params: dict[str, Any],
    *,
    settings: Settings,
    session_id: str,
    operation: str,
    sensitive_keys: frozenset[str] = SENSITIVE_PARAMETER_KEYS,
) -> dict[str, Any]:
    """Decrypt protected job parameters immediately prior to in-memory worker execution."""
    if not params:
        return {}

    decrypted = dict(params)
    aesgcm: AESGCM | None = None

    for key in sensitive_keys:
        if key not in decrypted:
            continue
        value = decrypted[key]
        if value == "***":
            raise ProcessingError(
                "Sensitive job credentials were already scrubbed and cannot be reused.",
                code=ErrorCode.INVALID_JOB_STATE,
            )
        if not _is_encrypted_envelope(value):
            continue

        version = value.get(_ENC_MARKER)
        encoded = value.get("ct")
        if version != _ENC_VERSION or not isinstance(encoded, str) or not encoded:
            raise ProcessingError(
                "Protected job parameters are malformed and cannot be processed.",
                code=ErrorCode.INTERNAL_ERROR,
            )

        if aesgcm is None:
            aesgcm = AESGCM(_derive_job_secret_key(settings))

        try:
            raw = base64.urlsafe_b64decode(encoded.encode("ascii"))
            if len(raw) <= _NONCE_BYTES + 16:
                raise ValueError("Ciphertext envelope truncated.")
            nonce = raw[:_NONCE_BYTES]
            ciphertext = raw[_NONCE_BYTES:]
            aad = _build_aad(session_id, operation, key)
            plaintext = aesgcm.decrypt(nonce, ciphertext, aad).decode("utf-8")
        except (InvalidTag, ValueError, UnicodeDecodeError) as exc:
            raise ProcessingError(
                "Protected job parameters failed integrity verification.",
                code=ErrorCode.INTERNAL_ERROR,
            ) from exc

        decrypted[key] = plaintext

    return decrypted


def has_scrubbed_sensitive_parameters(
    params: dict[str, Any] | None,
    sensitive_keys: frozenset[str] = SENSITIVE_PARAMETER_KEYS,
) -> bool:
    """Return True when any sensitive parameter key has already been replaced with the redaction sentinel."""
    if not params:
        return False
    return any(params.get(key) == "***" for key in sensitive_keys if key in params)
