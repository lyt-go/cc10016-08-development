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


class ReleaseSignoffPayload(BaseModel):
    """分布复核签收登记：一批救护记录 + 签收编号（同号重投幂等）。"""

    签收编号: str
    批次号: str
    rescue_ids: list[int] = Field(default_factory=list)
    签收人: str = ""
    实际放归地点: dict[str, str] = Field(default_factory=dict)


class SignoffWithdrawPayload(BaseModel):
    """签收撤回：不带 rescue_id 表示整单撤回。"""

    rescue_id: int | None = None
    原因: str = ""
