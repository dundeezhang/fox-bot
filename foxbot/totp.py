"""RFC 6238 TOTP (Google Authenticator compatible), standard library only."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
import urllib.parse

STEP, DIGITS = 30, 6


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _key(secret: str) -> bytes:
    s = secret.strip().replace(" ", "").upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def code_at(secret: str, counter: int, digits: int = DIGITS, algo=hashlib.sha1) -> str:
    h = hmac.new(_key(secret), struct.pack(">Q", counter), algo).digest()
    o = h[-1] & 0x0F
    n = (struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(n).zfill(digits)


def verify(secret: str, code: str, last_counter: int, now: float | None = None, window: int = 1) -> int | None:
    """Return the matched counter if ``code`` is valid and newer than ``last_counter`` (no replays), else None."""
    code = code.strip().replace(" ", "")
    if not (code.isdigit() and len(code) == DIGITS):
        return None
    c = int((now if now is not None else time.time()) // STEP)
    for d in range(-window, window + 1):
        cand = c + d
        if cand > last_counter and hmac.compare_digest(code_at(secret, cand), code):
            return cand
    return None


def otpauth_uri(secret: str, account: str, issuer: str = "foxbot") -> str:
    label = urllib.parse.quote(f"{issuer}:{account}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={urllib.parse.quote(issuer)}&digits={DIGITS}&period={STEP}"
