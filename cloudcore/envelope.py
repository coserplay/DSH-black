"""Signed envelopes: HMAC-SHA256 + monotonic version + replay protection."""

import hashlib
import hmac
import json
import time

from cloudcore import audit

_DEFAULT_KEY = b"dsh-black-cloudcore-envelope-key-v1"
_KEY = _DEFAULT_KEY
_LAST_SIGNED = 0
_LAST_ACCEPTED = 0
_SEEN = set()


def reset():
    global _LAST_SIGNED, _LAST_ACCEPTED, _SEEN
    _LAST_SIGNED = 0
    _LAST_ACCEPTED = 0
    _SEEN = set()


def configure_key(key):
    global _KEY
    if isinstance(key, str):
        key = key.encode("utf-8")
    if not key:
        raise ValueError("key must not be empty")
    _KEY = bytes(key)


def _canon(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def _mac(payload, version, ts, source, key=None):
    k = _KEY if key is None else (key.encode("utf-8") if isinstance(key, str) else key)
    msg = _canon({"payload": payload, "version": version, "ts": ts, "source": source})
    return hmac.new(k, msg, hashlib.sha256).hexdigest()


def _env_digest(env):
    return hashlib.sha256(_canon(env)).hexdigest()


def sign(payload, version=None, source=None, ts=None, key=None):
    """Sign payload into an envelope with a monotonic version."""
    global _LAST_SIGNED
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8", "replace")
    if version is None:
        version = max(_LAST_SIGNED, _LAST_ACCEPTED) + 1
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise ValueError("version must be a positive integer")
    ts = time.time() if ts is None else float(ts)
    mac = _mac(payload, version, ts, source, key=key)
    env = {
        "payload": payload,
        "version": version,
        "ts": ts,
        "source": source,
        "alg": "HMAC-SHA256",
        "mac": mac,
    }
    if version > _LAST_SIGNED:
        _LAST_SIGNED = version
    return env


def _reject(reason, version=None, **extra):
    audit("envelope_verify", result="rejected", reason=reason,
          version=version, **extra)
    return {"ok": False, "reason": reason, "version": version}


def verify(envelope, key=None, expected_source=None):
    """Verify signature, source, replay and monotonic version."""
    global _LAST_ACCEPTED
    if not isinstance(envelope, dict):
        return _reject("malformed_envelope")
    version = envelope.get("version")
    if "mac" not in envelope or envelope.get("mac") in (None, ""):
        return _reject("signature_missing", version=version)
    for required in ("payload", "version", "ts"):
        if required not in envelope:
            return _reject("malformed_envelope", version=version,
                           missing=required)
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        return _reject("invalid_version", version=version)
    expected_mac = _mac(envelope.get("payload"), version, envelope.get("ts"),
                        envelope.get("source"), key=key)
    if not hmac.compare_digest(str(envelope.get("mac", "")), expected_mac):
        return _reject("signature_invalid", version=version)
    if expected_source is not None and envelope.get("source") != expected_source:
        return _reject("cross_source", version=version,
                       source=envelope.get("source"), expected=expected_source)
    digest = _env_digest(envelope)
    if digest in _SEEN:
        return _reject("replay", version=version)
    if version < _LAST_ACCEPTED:
        return _reject("version_rollback", version=version,
                       last_accepted=_LAST_ACCEPTED)
    if version == _LAST_ACCEPTED:
        return _reject("old_version", version=version,
                       last_accepted=_LAST_ACCEPTED)
    _LAST_ACCEPTED = version
    _SEEN.add(digest)
    audit("envelope_verify", result="ok", version=version,
          source=envelope.get("source"))
    return {"ok": True, "reason": "ok", "version": version,
            "payload": envelope.get("payload")}


def last_accepted():
    return _LAST_ACCEPTED


def last_signed():
    return _LAST_SIGNED
