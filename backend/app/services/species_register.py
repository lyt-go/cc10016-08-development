"""物种登记领域服务：字段、状态和动作来自业务配置；「更新信息」联动分布复核签收。"""
from __future__ import annotations

from typing import Any

from app.release_signoff import sync_species_distribution
from app.services.base import BaseModuleService


class SpeciesRegisterService(BaseModuleService):
    MODULE = "species_register"
    ENTITY = "物种档案"
    OPERATION_TERM = "确认入库"
    LIST_FIELDS = ["物种名称", "保护等级", "分布区域", "种群数量", "栖息地类型", "登记人", "登记日期", "备注说明"]
    REQUIRED_FIELDS = ["物种名称", "保护等级", "分布区域"]
    STATUS_ORDER = ["待登记", "已入库", "已更新", "已存档"]
    ACTION_RULES = {"确认入库": "已入库", "更新信息": "已更新", "存档记录": "已存档"}
    NEGATIVE_ACTIONS = []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry, message = super().run_action(entry_id, action)
        if entry is None or action != "更新信息":
            return entry, message
        # 更新信息必须凭分布复核签收同步实际放归地点；已撤回的确认不会进入结果。
        sync = sync_species_distribution(entry_id)
        evidence = sync.get("分布佐证", [])
        if evidence:
            marks = "、".join(f'{item["地点"]}#{item["来源签收"]}' for item in evidence)
            message += f"；已凭分布复核签收同步实际放归地点：{marks}"
        else:
            message += "；当前无确证的放归签收佐证"
        pending = sync.get("待核对签收", [])
        if pending:
            message += f"；{len(pending)} 条放归签收因物种名称相近待核对，未写入分布"
        return entry, message
