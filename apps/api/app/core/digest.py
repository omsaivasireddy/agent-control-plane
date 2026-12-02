"""Deterministic hashing for action arguments.

Approvals are bound to a digest of the exact tool arguments (spec rule 4), so the
canonical form must not depend on key order or whitespace. Values are not coerced:
``1`` and ``1.0`` are different payloads and hash differently.
"""

import hashlib
import json
from collections.abc import Mapping
from typing import Any


def canonical_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def digest_args(args: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json(args).encode("utf-8")).hexdigest()
