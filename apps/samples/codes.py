"""
Unique Sample ID / CRC code generation (Phase 1: "unique Sample ID generation").

- Sample code: DC-SMP-<year>-<4+ digit sequence>, e.g. DC-SMP-2026-0001 (sequence restarts each year).
- CRC code:    next number after the highest numeric CRC code in use (starting at 87500,
               matching the CRC ledger style e.g. 87563).

Codes are allocated inside the caller's transaction while holding a PostgreSQL advisory
lock, so two registrations at the same moment can never receive the same code. The DB
unique constraints on sample_code / crc_code remain the final safeguard.
"""
import re

from django.db import connection
from django.utils import timezone

from .models import Sample

CRC_START = 87500
_SAMPLE_LOCK_KEY = 874_501  # arbitrary constant app-wide advisory lock ids
_CRC_LOCK_KEY = 874_502


def _advisory_lock(key: int) -> None:
    """Transaction-scoped lock (released at commit/rollback). No-op on non-PostgreSQL."""
    if connection.vendor == 'postgresql':
        with connection.cursor() as cur:
            cur.execute('SELECT pg_advisory_xact_lock(%s)', [key])


def next_sample_code(year: int | None = None) -> str:
    _advisory_lock(_SAMPLE_LOCK_KEY)
    year = year or timezone.localdate().year
    prefix = f"DC-SMP-{year}-"
    pattern = re.compile(rf"^{re.escape(prefix)}(\d+)$")
    highest = 0
    for code in Sample.objects.filter(sample_code__startswith=prefix).values_list('sample_code', flat=True):
        match = pattern.match(code)
        if match:
            highest = max(highest, int(match.group(1)))
    candidate = highest + 1
    while Sample.objects.filter(sample_code=f"{prefix}{candidate:04d}").exists():
        candidate += 1
    return f"{prefix}{candidate:04d}"


def next_crc_code() -> str:
    _advisory_lock(_CRC_LOCK_KEY)
    highest = CRC_START - 1
    for code in Sample.objects.filter(crc_code__regex=r'^\d+$').values_list('crc_code', flat=True):
        highest = max(highest, int(code))
    candidate = highest + 1
    while Sample.objects.filter(crc_code=str(candidate)).exists():
        candidate += 1
    return str(candidate)
