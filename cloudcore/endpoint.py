"""Endpoint pinning with certificate fingerprint comparison (A37)."""

import hashlib
import re
import socket
import ssl
import time
from urllib.parse import urlparse

from cloudcore import audit

_PINS = {}


def reset():
    _PINS.clear()


def _normalize_url(url):
    u = str(url or "").strip()
    if not u:
        raise ValueError("url is required")
    if "://" not in u:
        u = "https://" + u
    return u.rstrip("/")


def normalize_fingerprint(fp):
    """Normalize a SHA-256 certificate fingerprint to lowercase hex."""
    if fp is None:
        return None
    s = str(fp).strip().lower()
    s = re.sub(r"^sha256[:=]", "", s)
    s = re.sub(r"[:\-\s]", "", s)
    if not re.fullmatch(r"[0-9a-f]{16,128}", s):
        raise ValueError("invalid certificate fingerprint")
    return s


def fetch_fingerprint(url, timeout=2.0):
    """Fetch the peer certificate SHA-256 fingerprint over TLS."""
    parsed = urlparse(_normalize_url(url))
    host = parsed.hostname
    port = parsed.port or 443
    if not host:
        raise ValueError("url has no host")
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with socket.create_connection((host, port), timeout=timeout) as raw:
            with ctx.wrap_socket(raw, server_hostname=host) as tls:
                der = tls.getpeercert(binary_form=True)
    except OSError as exc:
        raise ConnectionError(f"cannot fetch certificate: {exc}") from exc
    if not der:
        raise ConnectionError("no peer certificate")
    return hashlib.sha256(der).hexdigest()


def pin(url, fingerprint=None, timeout=2.0):
    """Pin an endpoint to a certificate fingerprint (fetched if not given)."""
    key = _normalize_url(url)
    if fingerprint is None:
        if not key.lower().startswith("https://"):
            raise ValueError("fingerprint is required for non-TLS endpoints")
        fingerprint = fetch_fingerprint(key, timeout=timeout)
    fp = normalize_fingerprint(fingerprint)
    if not fp:
        raise ValueError("invalid certificate fingerprint")
    rec = {"url": key, "fingerprint": fp, "pinned_at": time.time()}
    _PINS[key] = rec
    audit("endpoint_pin", url=key, fingerprint=fp, result="pinned")
    return dict(rec)


def is_pinned(url):
    try:
        return _normalize_url(url) in _PINS
    except ValueError:
        return False


def get_pin(url):
    rec = _PINS.get(_normalize_url(url))
    return dict(rec) if rec else None


def check(url, fingerprint=None):
    """Return ``"ok"`` only when the endpoint is pinned and the cert matches."""
    try:
        key = _normalize_url(url)
    except ValueError as exc:
        audit("endpoint_check", url=str(url), result="rejected",
              reason="invalid_endpoint")
        return "rejected"
    rec = _PINS.get(key)
    if rec is None:
        audit("endpoint_check", url=key, result="rejected", reason="unpinned_endpoint")
        return "rejected"
    if fingerprint is None:
        # Without an observation we cannot prove the cert has not changed;
        # does not silently pass on a changed endpoint. Re-fetch when possible.
        if key.lower().startswith("https://"):
            try:
                fetched = fetch_fingerprint(key)
            except Exception as exc:  # network unavailable
                audit("endpoint_check", url=key, result="rejected",
                      reason="fingerprint_unavailable", error=str(exc))
                return "rejected"
            current = normalize_fingerprint(fetched)
        else:
            audit("endpoint_check", url=key, result="rejected",
                  reason="fingerprint_unavailable")
            return "rejected"
    else:
        try:
            current = normalize_fingerprint(fingerprint)
        except ValueError:
            audit("endpoint_check", url=key, result="rejected",
                  reason="invalid_fingerprint")
            return "rejected"
    if current != rec["fingerprint"]:
        audit("endpoint_check", url=key, expected=rec["fingerprint"],
              actual=current, result="rejected", reason="cert_changed")
        return "rejected"
    audit("endpoint_check", url=key, fingerprint=current, result="ok")
    return "ok"


def unpin(url):
    key = _normalize_url(url)
    rec = _PINS.pop(key, None)
    if rec:
        audit("endpoint_unpin", url=key, result="unpinned")
    return rec is not None
