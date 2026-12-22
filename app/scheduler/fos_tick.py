"""Family OS scheduler tick: recurring money rules and insurance installments.

Only one tick runs at a time across workers (Postgres advisory lock). Each
item is committed separately so one failure can't block the rest.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.scheduler.insurance_installment_cron import run_insurance_installments
from app.scheduler.money_rule_cron import run_money_rules_cron

logger = logging.getLogger(__name__)

TICK_LOCK_KEY = 7_340_211


async def run_fos_tick(
    session: AsyncSession, now: datetime | None = None, force: bool = False
) -> dict:
    now = now or datetime.now(timezone.utc)
    # Session-level advisory locks belong to one connection, and the ORM session
    # returns its connection to the pool on every commit, so hold it separately.
    async with session.bind.connect() as lock_conn:
        got_lock = (
            await lock_conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": TICK_LOCK_KEY})
        ).scalar_one()
        if not got_lock:
            logger.info("Another scheduler tick is running; skipping")
            return {"skipped": True, "money_rules_applied": 0, "insurance_installments_paid": 0}
        try:
            money = await run_money_rules_cron(session, now=now, force=force)
            insurance = await run_insurance_installments(session, now=now)
            return {
                "money_rules_applied": money,
                "insurance_installments_paid": insurance,
                "forced": force,
            }
        finally:
            try:
                await lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": TICK_LOCK_KEY})
                await lock_conn.commit()
            except BaseException:
                # The engine is shared and long-lived: a connection that could not
                # release the lock must not go back to the pool still holding it.
                await lock_conn.invalidate()
                raise
