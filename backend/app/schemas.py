"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    action: str
    remark: str | None = None


class SupplementClaimPayload(BaseModel):
    deliver_no: str
    round_no: str
    part_no: int
    operator: str = "on-call"
    claim_time: str


class FragmentInitPayload(BaseModel):
    deliver_no: str
    part_count: int
    version: str
    missing_parts: list[int] = Field(default_factory=list)
    round_no: str = "v1"


class SupplementReceiptPayload(BaseModel):
    outcome: str
    version: str
    content: str = ""
    receipt_time: str


class SupplementVerifyPayload(BaseModel):
    target_present: bool
    observed_content: str = ""
    verify_time: str


class ReplacementPartPayload(BaseModel):
    deliver_no: str
    part_no: int
    version: str
    round_no: str = "v2"
