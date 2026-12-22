"""Tools shared by the MCP endpoint and the in-app assistant."""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.analytics.analytics_service import AnalyticsService
from app.api.routes.debt.simple_debt_schemas import DebtCreateRequest, DebtPaymentCreateRequest
from app.api.routes.debt.simple_debt_service import SimpleDebtService
from app.api.routes.family.model import Family
from app.api.routes.money.money_schemas import MoneyEventCreateRequest, MoneyRuleCreateRequest
from app.api.routes.money.money_service import MoneyService
from app.api.routes.user.model import UserFamilyLink
from app.api.schemas.pagination import PaginationParams


def _json(value):
    if isinstance(value, dict):
        return {key: _json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json(item) for item in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Decimal):
        return float(value)
    return value


def _money(row) -> dict:
    return {
        "id": str(row.id),
        "scope": row.scope,
        "familyId": str(row.family_id) if row.family_id else None,
        "kind": row.kind,
        "name": row.name,
        "amount": float(row.amount),
        "status": getattr(row, "status", None),
        "frequency": getattr(row, "frequency", None),
        "nextRunAt": row.next_run_at.isoformat() if getattr(row, "next_run_at", None) else None,
        "occurredAt": row.occurred_at.isoformat() if getattr(row, "occurred_at", None) else None,
    }


WRITE_TOOLS = {
    "create_debt",
    "record_debt_payment",
    "create_recurring",
    "log_money",
}


SCOPE_PROP = {
    "type": "string",
    "enum": ["FAMILY", "PERSONAL"],
    "description": "Leave out to use the workspace the person is looking at",
}

TOOLS = [
    {
        "name": "list_workspaces",
        "description": "List the families this person belongs to, plus whether they have a personal workspace.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        "read_only": True,
    },
    {
        "name": "get_overview",
        "description": "Balances, this month and last month, six months of income and expenses, open debts, and upcoming recurring items.",
        "parameters": {
            "type": "object",
            "properties": {
                "scope": SCOPE_PROP,
                "familyId": {"type": "string"},
                "months": {"type": "integer", "minimum": 1, "maximum": 24},
            },
        },
        "read_only": True,
    },
    {
        "name": "spending_summary",
        "description": 'Totals of expenses (or income) for the whole family, for the person asking (member "me"), or for one member by name, optionally for one category and a date range. Default dates: this month so far.',
        "parameters": {
            "type": "object",
            "properties": {
                "scope": SCOPE_PROP,
                "familyId": {"type": "string"},
                "kind": {"type": "string", "enum": ["EXPENSE", "INCOME"]},
                "member": {"type": "string", "description": "me, all, or a member's name"},
                "category": {"type": "string"},
                "fromDate": {"type": "string", "description": "YYYY-MM-DD"},
                "toDate": {"type": "string", "description": "YYYY-MM-DD"},
            },
        },
        "read_only": True,
    },
    {
        "name": "list_debts",
        "description": "List debts the household borrowed. Remaining is amount minus payments.",
        "parameters": {
            "type": "object",
            "properties": {
                "scope": SCOPE_PROP,
                "familyId": {"type": "string"},
                "status": {"type": "string", "enum": ["OPEN", "SETTLED"]},
            },
        },
        "read_only": True,
    },
    {
        "name": "create_debt",
        "description": "Record money the household borrowed.",
        "parameters": {
            "type": "object",
            "properties": {
                "scope": SCOPE_PROP,
                "familyId": {"type": "string"},
                "name": {"type": "string"},
                "amount": {"type": "number"},
                "counterparty": {"type": "string"},
                "dueDate": {"type": "string", "description": "YYYY-MM-DD"},
                "notes": {"type": "string"},
            },
            "required": ["name", "amount"],
        },
        "read_only": False,
    },
    {
        "name": "record_debt_payment",
        "description": "Record a payment towards a debt. affectsBalance takes the money out of savings.",
        "parameters": {
            "type": "object",
            "properties": {
                "debtId": {"type": "string"},
                "amount": {"type": "number"},
                "affectsBalance": {"type": "boolean"},
                "note": {"type": "string"},
            },
            "required": ["debtId", "amount"],
        },
        "read_only": False,
    },
    {
        "name": "list_recurring",
        "description": "List recurring income and expenses.",
        "parameters": {
            "type": "object",
            "properties": {
                "scope": SCOPE_PROP,
                "familyId": {"type": "string"},
                "kind": {"type": "string", "enum": ["INCOME", "EXPENSE"]},
            },
        },
        "read_only": True,
    },
    {
        "name": "create_recurring",
        "description": "Add a recurring income or expense. nextRunAt is an ISO datetime; omit it to start now.",
        "parameters": {
            "type": "object",
            "properties": {
                "scope": SCOPE_PROP,
                "familyId": {"type": "string"},
                "kind": {"type": "string", "enum": ["INCOME", "EXPENSE"]},
                "name": {"type": "string"},
                "amount": {"type": "number"},
                "frequency": {"type": "string", "enum": ["DAILY", "WEEKLY", "BIWEEKLY", "MONTHLY", "QUARTERLY", "YEARLY"]},
                "nextRunAt": {"type": "string"},
            },
            "required": ["kind", "name", "amount"],
        },
        "read_only": False,
    },
    {
        "name": "log_money",
        "description": "Log a one-off income or expense. This moves the savings balance.",
        "parameters": {
            "type": "object",
            "properties": {
                "scope": SCOPE_PROP,
                "familyId": {"type": "string"},
                "kind": {"type": "string", "enum": ["INCOME", "EXPENSE"]},
                "name": {"type": "string"},
                "amount": {"type": "number"},
                "occurredAt": {"type": "string"},
            },
            "required": ["kind", "name", "amount"],
        },
        "read_only": False,
    },
    {
        "name": "list_transactions",
        "description": "Recent one-off and recurring money events.",
        "parameters": {
            "type": "object",
            "properties": {
                "scope": SCOPE_PROP,
                "familyId": {"type": "string"},
                "kind": {"type": "string", "enum": ["INCOME", "EXPENSE"]},
            },
        },
        "read_only": True,
    },
]


def _compact_overview(data: dict, months: int) -> dict:
    return {
        "currency": data.get("currency"),
        "balance": data.get("balance"),
        "thisMonth": data.get("this_month"),
        "lastMonth": data.get("last_month"),
        "monthly": (data.get("monthly") or [])[-months:],
        "expenseByCategory": (data.get("expense_by_category") or [])[:8],
        "incomeByCategory": (data.get("income_by_category") or [])[:8],
        "byMember": data.get("by_member") or [],
        "debts": data.get("debts"),
        "upcoming": [
            {"name": u.get("name"), "amount": u.get("amount"), "date": u.get("next_run_at") or u.get("due_at") or u.get("date")}
            for u in (data.get("upcoming") or [])[:5]
        ],
    }


def openai_tools() -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool["description"],
                "parameters": tool["parameters"],
            },
        }
        for tool in TOOLS
    ]


class ToolRunner:
    def __init__(
        self,
        session: AsyncSession,
        user_id: UUID,
        *,
        read_only: bool,
        default_scope: str = "FAMILY",
        default_family_id: UUID | None = None,
    ):
        self.session = session
        self.user_id = user_id
        self.read_only = read_only
        self.default_scope = default_scope
        self.default_family_id = default_family_id

    async def call(self, name: str, arguments: dict | None) -> dict:
        arguments = arguments or {}
        known = {tool["name"] for tool in TOOLS}
        if name not in known:
            raise HTTPException(status_code=400, detail=f"Unknown tool {name}")
        if self.read_only and name in WRITE_TOOLS:
            raise HTTPException(status_code=403, detail="This token is read-only")
        handler = getattr(self, name)
        return _json(await handler(arguments))

    def _scope(self, arguments: dict) -> tuple[str, UUID | None]:
        raw_scope = arguments.get("scope")
        scope = str(raw_scope).upper() if raw_scope else self.default_scope
        raw = arguments.get("familyId") or arguments.get("family_id")
        family_id = UUID(str(raw)) if raw else (self.default_family_id if scope == "FAMILY" else None)
        if scope == "FAMILY" and family_id is None:
            raise HTTPException(status_code=400, detail="Say which family: call list_workspaces for the familyId")
        return scope, family_id

    def _with_scope(self, arguments: dict) -> dict:
        data = dict(arguments)
        scope, family_id = self._scope(data)
        data["scope"] = scope
        if family_id:
            data["familyId"] = str(family_id)
        else:
            data.pop("familyId", None)
            data.pop("family_id", None)
        return data

    async def list_workspaces(self, arguments: dict) -> dict:
        rows = (
            await self.session.execute(
                select(Family, UserFamilyLink.is_family_manager)
                .join(UserFamilyLink, UserFamilyLink.family_id == Family.id)
                .where(UserFamilyLink.user_id == self.user_id)
                .order_by(Family.name)
            )
        ).all()
        return {
            "families": [
                {"id": str(family.id), "name": family.name, "currency": family.currency, "isHead": bool(head)}
                for family, head in rows
            ],
            "hasPersonal": True,
        }

    async def get_overview(self, arguments: dict) -> dict:
        scope, family_id = self._scope(arguments)
        months = int(arguments.get("months") or 6)
        data = await AnalyticsService(self.session).overview(self.user_id, scope, family_id, months)
        return _compact_overview(data, months)

    async def spending_summary(self, arguments: dict) -> dict:
        from app.agent.spending import spending_summary

        scope, family_id = self._scope(arguments)
        return await spending_summary(
            self.session,
            user_id=self.user_id,
            scope=scope,
            family_id=family_id,
            kind=(arguments.get("kind") or "EXPENSE").upper(),
            member=arguments.get("member"),
            category=arguments.get("category"),
            from_date=arguments.get("fromDate"),
            to_date=arguments.get("toDate"),
        )

    async def list_debts(self, arguments: dict) -> dict:
        scope, family_id = self._scope(arguments)
        service = SimpleDebtService(self.session)
        items, total, _is_head = await service.list_debts(
            self.user_id,
            scope,
            family_id,
            arguments.get("status"),
            pagination=PaginationParams(page=1, page_size=50),
        )
        return {
            "total": total,
            "items": [
                {
                    "id": str(debt.id),
                    "name": debt.name,
                    "counterparty": debt.counterparty,
                    "amount": float(debt.amount),
                    "amountPaid": float(debt.amount_paid),
                    "remaining": float(debt.amount - debt.amount_paid),
                    "status": debt.status,
                    "dueDate": debt.due_date.isoformat() if debt.due_date else None,
                }
                for debt in items
            ],
        }

    async def create_debt(self, arguments: dict) -> dict:
        debt = await SimpleDebtService(self.session).create_debt(
            self.user_id, DebtCreateRequest.model_validate(self._with_scope(arguments))
        )
        return {"id": str(debt.id), "name": debt.name, "status": debt.status, "remaining": float(debt.amount - debt.amount_paid)}

    async def record_debt_payment(self, arguments: dict) -> dict:
        debt_id = UUID(str(arguments["debtId"]))
        payload = DebtPaymentCreateRequest.model_validate(arguments)
        debt = await SimpleDebtService(self.session).record_payment(self.user_id, debt_id, payload)
        return {"id": str(debt.id), "amountPaid": float(debt.amount_paid), "status": debt.status}

    async def list_recurring(self, arguments: dict) -> dict:
        scope, family_id = self._scope(arguments)
        rows, total = await MoneyService(self.session).list_rules(
            self.user_id,
            scope,
            family_id,
            arguments.get("kind"),
            pagination=PaginationParams(page=1, page_size=50),
        )
        return {"total": total, "items": [_money(row) for row in rows]}

    async def create_recurring(self, arguments: dict) -> dict:
        data = self._with_scope(arguments)
        data.setdefault("nextRunAt", datetime.now().astimezone().isoformat())
        data.setdefault("frequency", "MONTHLY")
        rule = await MoneyService(self.session).create_rule(self.user_id, MoneyRuleCreateRequest.model_validate(data))
        return _money(rule)

    async def log_money(self, arguments: dict) -> dict:
        event = await MoneyService(self.session).create_event(
            self.user_id, MoneyEventCreateRequest.model_validate(self._with_scope(arguments))
        )
        return _money(event)

    async def list_transactions(self, arguments: dict) -> dict:
        scope, family_id = self._scope(arguments)
        rows, total = await MoneyService(self.session).list_events(
            self.user_id,
            scope,
            family_id,
            arguments.get("kind"),
            pagination=PaginationParams(page=1, page_size=20),
        )
        return {"total": total, "items": [_money(row) for row in rows]}


def tool_text(result: dict) -> str:
    return json.dumps(result, default=str)
