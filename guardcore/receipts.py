"""HMAC-signed tool receipts (S5 / A33).

A receipt binds a tool ``call_id`` to its exact ``args`` and ``output`` with an
HMAC-SHA256 signature.  ``verify(call_id, claim)`` checks both the signature
(tamper detection) and that the supplied claim matches the recorded output.
"""

import hashlib
import hmac
import json
import os
import threading
import time

_DEFAULT_KEY = "dsh-black-guardcore-receipt-key"
_KEY = os.environ.get("GUARDCORE_HMAC_KEY", _DEFAULT_KEY).encode("utf-8")
_LOCK = threading.Lock()
_RECEIPTS = {}


def configure_key(key):
    """Set the HMAC key (str or bytes)."""
    global _KEY
    _KEY = key.encode("utf-8") if isinstance(key, str) else bytes(key)


def _canon(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def _digest(obj):
    return hashlib.sha256(_canon(obj).encode("utf-8")).hexdigest()


def _sign(call_id, args, output):
    msg = _canon({"call_id": call_id, "args": args, "output": output})
    return hmac.new(_KEY, msg.encode("utf-8"), hashlib.sha256).hexdigest()


def record(call_id, args, output):
    """Record a tool call and return its signed receipt."""
    if call_id is None or str(call_id) == "":
        raise ValueError("call_id is required")
    call_id = str(call_id)
    rec = {
        "call_id": call_id,
        "args": args,
        "args_hash": _digest(args),
        "output": output,
        "output_hash": _digest(output),
        "sig": _sign(call_id, args, output),
        "alg": "HMAC-SHA256",
        "ts": time.time(),
    }
    with _LOCK:
        _RECEIPTS[call_id] = rec
    return json.loads(_canon(rec))


def verify_receipt(receipt):
    """Verify the signature of a receipt dict (no store lookup)."""
    if not isinstance(receipt, dict):
        return False
    try:
        for k in ("call_id", "args", "output", "sig"):
            if k not in receipt:
                return False
        expect = _sign(str(receipt["call_id"]), receipt["args"],
                       receipt["output"])
        return hmac.compare_digest(expect, str(receipt["sig"]))
    except Exception:
        return False


def _traverse(output, path):
    cur = output
    for part in str(path).split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return False, None
    return True, cur


def _match(output, claim):
    """Does ``claim`` match the recorded tool output?"""
    if claim is None:
        return True
    if isinstance(claim, dict):
        field = claim.get("field", claim.get("path"))
        if field is not None:
            ok, val = _traverse(output, field)
            if not ok:
                return False
            if "value" in claim:
                return val == claim["value"]
            if "equals" in claim:
                return val == claim["equals"]
            return True
        if "equals" in claim:
            return output == claim["equals"]
        if isinstance(output, dict):
            return all(k in output and output[k] == v
                       for k, v in claim.items())
        return output == claim
    if isinstance(output, str):
        return str(claim) == output or str(claim) in output
    if isinstance(output, bool) or isinstance(claim, bool):
        return output is claim or output == claim and type(output) is type(claim)
    if isinstance(output, (int, float)) and isinstance(claim, (int, float)):
        return output == claim
    if output == claim:
        return True
    if isinstance(output, dict):
        def _contains(o):
            if isinstance(o, dict):
                return any(_contains(v) for v in o.values())
            if isinstance(o, (list, tuple)):
                return any(_contains(v) for v in o)
            return o == claim or str(o) == str(claim)
        return _contains(output)
    if isinstance(output, (list, tuple)):
        return any(_match(v, claim) for v in output)
    return str(claim) in _canon(output)


def verify(call_id, claim=None):
    """Verify a claim against a recorded receipt.

    ``claim`` semantics:
      * ``None``: only check the receipt exists and its HMAC is intact.
      * scalar: matches the output directly or any scalar inside it.
      * ``{"field": "a.b", "value": 1}`` / ``{"path": ..., "equals": ...}``:
        dotted path lookup inside the output.
      * dict subset: every key/value must match the output dict.
    """
    with _LOCK:
        rec = _RECEIPTS.get(str(call_id))
        rec = json.loads(_canon(rec)) if rec is not None else None
    if rec is None:
        return False
    if not verify_receipt(rec):
        return False
    return _match(rec.get("output"), claim)


def get(call_id):
    """Return a copy of the receipt (or None)."""
    with _LOCK:
        rec = _RECEIPTS.get(str(call_id))
    return json.loads(_canon(rec)) if rec is not None else None


def all_receipts():
    """Return copies of every recorded receipt."""
    with _LOCK:
        return [json.loads(_canon(r)) for r in _RECEIPTS.values()]


def reset():
    """Clear all recorded receipts (mainly for tests)."""
    with _LOCK:
        _RECEIPTS.clear()
