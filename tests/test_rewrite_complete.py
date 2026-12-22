"""Rewrite coverage: 18:00 snap."""

from datetime import datetime, timezone
from uuid import UUID

import pytest

from app.core.tz_eighteen import at_eighteen_utc


def test_at_eighteen_kolkata_is_1230_utc():
    when = datetime(2026, 9, 9, 8, 0, tzinfo=timezone.utc)
    snapped = at_eighteen_utc(when, "Asia/Kolkata")
    assert snapped.hour == 12
    assert snapped.minute == 30


def test_fos_tick_accepts_force_flag():
    import inspect
    from app.scheduler.fos_tick import run_fos_tick

    assert "force" in inspect.signature(run_fos_tick).parameters


def test_sso_mongo_id_is_not_a_uuid():
    with pytest.raises(ValueError):
        UUID("507f1f77bcf86cd799439011")
