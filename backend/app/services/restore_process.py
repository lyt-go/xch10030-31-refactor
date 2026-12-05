"""修复实施领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

实施记录额外携带「证据批次」（读取批次）：存量数据沿用同一批次，主任补录的步骤
进入新批次，使一次查证能识别来自两个不同读取批次的计划与证据。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services import restore_link


class RestoreProcessService(BaseModuleService):
    MODULE = "restore_process"
    ENTITY = "实施记录"
    OPERATION_TERM = "开始实施"
    ACTION_HOLD = None
    LIST_FIELDS = ["关联方案", "操作步骤", "使用材料", "操作效果", "前后影像", "操作人", "操作日期", "备注说明"]
    REQUIRED_FIELDS = ["关联方案", "操作步骤", "使用材料"]
    STATUS_ORDER = ["待实施", "实施中", "已完成", "需返工"]
    ACTION_RULES = {"开始实施": "实施中", "完成步骤": "已完成", "记录效果": "需返工", "返工重做": "待实施"}
    NEGATIVE_ACTIONS = []

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super()._create_entry(values)
        if entry is None:
            return entry, missing
        # 登记即补录：常规输入输出不变，只追加读取批次标记，供同次查证区分批次。
        entry["证据批次"] = values.get("证据批次") or restore_link.next_backfill_batch()
        return entry, []
