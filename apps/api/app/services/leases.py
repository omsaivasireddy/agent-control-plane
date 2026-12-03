"""Lease deadlines shared by runs and standalone actions.

The deadline is computed by the database clock; Python only supplies the duration.
"""

from datetime import timedelta

from sqlalchemy import func


def lease_deadline(lease_seconds: int):
    if lease_seconds <= 0:
        raise ValueError("lease_seconds must be positive")
    return func.now() + timedelta(seconds=lease_seconds)
