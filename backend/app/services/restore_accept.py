"""修复验收领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

「组织验收」时通过修复证据交接服务固化一轮快照：当次查证读到的方案、派出的工序
和本验收采用的验收依据被绑定到同一轮，写入与状态变更相同的事务。
事后再补录工序不会改动这一轮的取证内容，重新查看仍按当时所见复核。
"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services import restore_link


class RestoreAcceptService(BaseModuleService):
    MODULE = "restore_accept"
    ENTITY = "验收记录"
    OPERATION_TERM = "组织验收"
    ACTION_HOLD = None
    LIST_FIELDS = ["关联方案", "验收项目", "验收标准", "验收结果", "整改意见", "验收人", "验收日期", "备注说明"]
    REQUIRED_FIELDS = ["关联方案", "验收项目", "验收标准"]
    STATUS_ORDER = ["待验收", "验收中", "通过", "需整改", "不通过"]
    ACTION_RULES = {"组织验收": "验收中", "通过验收": "通过", "提出整改": "需整改", "验收不通过": "不通过"}
    NEGATIVE_ACTIONS = []

    def _run_action(self, entry_id: int, action: str):
        entry, message = super()._run_action(entry_id, action)
        if entry is None or action != "组织验收":
            return entry, message

        plan = restore_link.resolve_plan(entry)
        if plan is None:
            # 关联文本无法落到具体方案时不阻断验收，标明仍沿用原链，由人工核对。
            entry["证据轮次"] = restore_link.LEGACY_ROUND
            entry["修复证据交接"] = None
            return entry, f"{message}（关联方案暂未解析到具体方案，本轮仍引用原链核对）"

        handoff = restore_link.open_handoff(plan, entry)
        return entry, (
            f"{message}，已按第{handoff['round']}轮修复证据交接核对"
            f"（方案{plan['id']}、工序{len(handoff['process_refs'])}条、"
            f"批次{'、'.join(handoff['evidence_batches'])}）"
        )
