"""Keyset cursor helpers shared by list endpoints.

The cursor is ``base64url(created_at|id)``: opaque to clients, safe in a query string, and
stable across rows with the same timestamp because the id breaks the tie.
"""

import base64
import binascii
import uuid
from datetime import datetime

from fastapi import HTTPException, status


def encode_cursor(created_at: datetime, entity_id: uuid.UUID) -> str:
    raw = f"{created_at.isoformat()}|{entity_id}"
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii")


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
        created_at, entity_id = raw.split("|", 1)
        return datetime.fromisoformat(created_at), uuid.UUID(entity_id)
    except (binascii.Error, UnicodeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="invalid cursor"
        ) from exc
