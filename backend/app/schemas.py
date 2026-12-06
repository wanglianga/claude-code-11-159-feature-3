"""请求体 Pydantic 模型。"""
from __future__ import annotations

import re
from datetime import date

from pydantic import BaseModel, Field, field_validator

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _validate_future_date(v: str) -> str:
    if not DATE_RE.match(v or ""):
        raise ValueError("日期格式必须为 YYYY-MM-DD")
    try:
        d = date.fromisoformat(v)
    except ValueError as exc:
        raise ValueError("非法日期") from exc
    if d < date.today():
        raise ValueError("交付日期不能早于今天")
    return v


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class SpecInput(BaseModel):
    paper: str = Field(min_length=1, max_length=64)
    size_label: str = Field(min_length=1, max_length=64)
    size_mm: str = Field(min_length=1, max_length=64)
    sides: str = Field(pattern="^(single|double)$")
    quantity: int = Field(ge=1, le=1_000_000)
    delivery_date: str
    notes: str = Field(default="", max_length=1000)

    @field_validator("delivery_date")
    @classmethod
    def _date(cls, v: str) -> str:
        return _validate_future_date(v)


class OrderCreateIn(SpecInput):
    title: str = Field(min_length=1, max_length=120)


class QuoteLineIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    amount_fen: int = Field(ge=0, le=10_000_000_000)


class QuoteCreateIn(BaseModel):
    lines: list[QuoteLineIn] = Field(min_length=1, max_length=20)
    note: str = Field(default="", max_length=500)
    valid_days: int = Field(default=7, ge=1, le=60)


class ChangeRequestIn(BaseModel):
    reason: str = Field(min_length=5, max_length=500)
    spec: SpecInput


class CancelRequestIn(BaseModel):
    reason: str = Field(min_length=5, max_length=500)


class ReviewDecisionIn(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")
    note: str = Field(default="", max_length=1000)


class ClaimIn(BaseModel):
    station: str = Field(default="", max_length=64)


class CancelHandleIn(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")
    note: str = Field(default="", max_length=500)


class ChangeRejectIn(BaseModel):
    note: str = Field(default="", max_length=500)


# ---- 质检 / 返工 / 配送 ----

class QcChecksIn(BaseModel):
    check_content: bool
    check_paper: bool
    check_duplex: bool
    check_soil: bool


class InspectIn(BaseModel):
    checks: QcChecksIn
    note: str = Field(default="", max_length=1000)
    photo_file_ids: list[int] = Field(default_factory=list, max_length=6)


class RecheckIn(InspectIn):
    pass


class ProduceIn(BaseModel):
    include_samples: bool = True


class SampleSupplyIn(BaseModel):
    count: int = Field(ge=1, le=2)


class ReworkCreateIn(BaseModel):
    reason: str = Field(min_length=5, max_length=500)
    redo_qty: int | None = Field(default=None, ge=1)
    cost_bearer: str = Field(pattern="^(workshop|customer|factory)$")


class ReworkDecisionIn(BaseModel):
    decision: str = Field(pattern="^(approve|reject)$")
    note: str = Field(default="", max_length=500)


class ClaimReworkIn(BaseModel):
    station: str = Field(default="", max_length=64)


class DisposeIn(BaseModel):
    action: str = Field(pattern="^(scrap|repair)$")
    note: str = Field(min_length=2, max_length=500)


class DeliveryPickIn(BaseModel):
    qty: int = Field(ge=1)
    note: str = Field(default="", max_length=300)


class TraceOpenIn(BaseModel):
    unit_id: int | None = None
    reason: str = Field(min_length=5, max_length=500)


class TraceCloseIn(BaseModel):
    finding: str = Field(min_length=2, max_length=500)
    closed_note: str = Field(default="", max_length=500)
