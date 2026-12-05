"""修复证据交接领域：实施与验收共用一套关联逻辑，并固化每轮查证的证据交接结果。

设计要点：
- 实施（restore_process）与验收（restore_accept）不再各写一遍关联判断，统一走
  ``references_plan``，因此同一条「青铜鼎修复方案」关联文本在两处得到一致结论。
- 验收「组织验收」时由 :func:`open_handoff` 固化一份交接快照：当次查证读到的方案、
  派出的工序（可跨读取批次）和采用的验收依据必须处在同一轮，可相互印证。
- 快照持久化在通用键值台账中，与验收状态写入同一个事务；事后补录工序不会改写
  已组织验收当时取证的内容，重新查看仍能按当时所见关联复核。
- 对外只新增字段，不改动既有字段名与关联文本，存量数据仍能读出原有步骤。
"""
from __future__ import annotations

from datetime import datetime
from itertools import count
from typing import Any

from app.store import store

HANDOFF_PREFIX = "restore_handoff:"
LEGACY_ROUND = 0
LEGACY_BATCH = "存量批次"
# 补录批次在同一进程内保持序号递增并带时间戳，避免两次补录撞批次号。
_backfill_counter = count(1)


# ── 统一关联判断（实施 / 验收共用）────────────────────────────────


def references_plan(ref_text: Any, plan: dict[str, Any], artifact_name: str = "",
                    artifact_code: str = "") -> bool:
    """判断一条实施/验收记录的「关联方案」文本是否指向给定方案。

    规则与原链路的宽松文本匹配保持兼容（含 id、方案名、藏品名/编号包含匹配），
    但实施与验收现在共用这一份实现，避免两处规则漂移。
    """
    ref = str(ref_text or "")
    if not ref:
        return False
    if str(plan.get("id")) in ref:
        return True
    plan_name = f"{artifact_name}修复方案" if artifact_name else ""
    if plan_name and plan_name in ref:
        return True
    for token in (artifact_name, artifact_code):
        if token and token in ref:
            return True
    return False


def plan_artifact(plan: dict[str, Any]) -> tuple[str, str]:
    """从方案的「关联藏品」文本里尽量还原藏品名称/编号（供 id 不可用时的文本匹配）。"""
    ref = str(plan.get("关联藏品", ""))
    for artifact in store.rows("artifact_register"):
        name = str(artifact.get("藏品名称", ""))
        code = str(artifact.get("藏品编号", ""))
        if (name and name in ref) or (code and code in ref):
            return name, code
    return ref, ""


def records_for_plan(module: str, plan: dict[str, Any]) -> list[dict[str, Any]]:
    """按统一关联规则取某方案下的实施或验收记录。"""
    artifact_name, artifact_code = plan_artifact(plan)
    return [
        row for row in store.rows(module)
        if references_plan(row.get("关联方案", ""), plan, artifact_name, artifact_code)
    ]


# ── 读取批次 ────────────────────────────────────────────────────────


def next_backfill_batch() -> str:
    """主任补录实施步骤时使用的新读取批次号。"""
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    return f"补录批次-{stamp}-{next(_backfill_counter)}"


def evidence_batch_of(process_row: dict[str, Any]) -> str:
    """工序所属读取批次：显式标记优先，存量数据回落到「存量批次」。"""
    return str(process_row.get("证据批次") or LEGACY_BATCH)


def is_stable_process(process_row: dict[str, Any]) -> bool:
    """工序证据是否稳定：仍「待实施」的补录视为未稳定，其余（实施中/已完成/需返工）可取证。"""
    return process_row.get("status") != "待实施"


# ── 证据交接轮次 ────────────────────────────────────────────────────


def plan_rounds(plan_id: int) -> list[dict[str, Any]]:
    """某方案已经固化的全部交接轮次，按轮次顺序返回。"""
    return [
        item for item in store.kv_list(HANDOFF_PREFIX)
        if item.get("plan_id") == plan_id
    ]


def _stable_processes_for_plan(plan: dict[str, Any]) -> list[dict[str, Any]]:
    processes = records_for_plan("restore_process", plan)
    return [row for row in processes if is_stable_process(row)]


def open_handoff(plan: dict[str, Any], accept_row: dict[str, Any]) -> dict[str, Any]:
    """组织验收时固化一轮「修复证据交接结果」。

    必须在 ``store.edit`` 事务内调用（由验收服务保证），与验收状态同生共死。
    快照只截取当时已稳定的工序；未稳定补录不会混进本轮，而是留给下一轮查证。
    """
    plan_id = int(plan["id"])
    prior = plan_rounds(plan_id)
    round_no = (max((item.get("round", LEGACY_ROUND) for item in prior), default=LEGACY_ROUND) + 1)
    handoff_id = store.kv_next_seq(HANDOFF_PREFIX)

    processes = _stable_processes_for_plan(plan)
    batches = sorted({evidence_batch_of(row) for row in processes})
    process_refs = [
        {
            "id": row["id"],
            "操作步骤": row.get("操作步骤"),
            "使用材料": row.get("使用材料"),
            "操作效果": row.get("操作效果"),
            "status": row.get("status"),
            "证据批次": evidence_batch_of(row),
        }
        for row in processes
    ]

    handoff: dict[str, Any] = {
        "handoff_id": handoff_id,
        "round": round_no,
        "plan_id": plan_id,
        "plan_ref": plan.get("关联藏品"),
        "accept_id": accept_row.get("id"),
        "accept_ref": accept_row.get("关联方案"),
        "验收项目": accept_row.get("验收项目"),
        "验收标准": accept_row.get("验收标准"),
        "process_ids": [row["id"] for row in processes],
        "process_refs": process_refs,
        "evidence_batches": batches,
        "cross_batch": len(batches) > 1,
        "organized_at": datetime.now().isoformat(timespec="seconds"),
        "status": "已组织",
    }
    store.kv_put(f"{HANDOFF_PREFIX}{handoff_id}", handoff)
    accept_row["修复证据交接"] = handoff_id
    accept_row["证据轮次"] = round_no
    return handoff


def resolve_plan(accept_row: dict[str, Any]) -> dict[str, Any] | None:
    """按统一关联规则把验收记录解析到具体方案；无法落方案时返回 None（保留原链文本）。"""
    ref = accept_row.get("关联方案", "")
    for plan in store.rows("restore_plan"):
        artifact_name, artifact_code = plan_artifact(plan)
        if references_plan(ref, plan, artifact_name, artifact_code):
            return plan
    return None


def list_handoffs(plan_id: int | None = None,
                  accept_id: int | None = None) -> list[dict[str, Any]]:
    """查询交接结果，可按方案或验收记录过滤；附带当前视角下的稳定性说明。"""
    items = store.kv_list(HANDOFF_PREFIX)
    if plan_id is not None:
        items = [item for item in items if item.get("plan_id") == plan_id]
    if accept_id is not None:
        items = [item for item in items if item.get("accept_id") == accept_id]

    # 当前所有实施记录按方案分组，判断已固化轮次引用的批次现在是否仍稳定。
    unstable_now: dict[int, set[str]] = {}
    for row in store.rows("restore_process"):
        if not is_stable_process(row):
            for plan in store.rows("restore_plan"):
                artifact_name, artifact_code = plan_artifact(plan)
                if references_plan(row.get("关联方案", ""), plan, artifact_name, artifact_code):
                    unstable_now.setdefault(int(plan["id"]), set()).add(evidence_batch_of(row))

    result: list[dict[str, Any]] = []
    for item in items:
        annotated = dict(item)
        pending_batches = sorted(
            unstable_now.get(int(item["plan_id"]), set()) - set(item.get("evidence_batches", []))
        )
        annotated["当前未稳定补录批次"] = pending_batches
        annotated["仍引用原链"] = bool(pending_batches)
        result.append(annotated)
    return result


# ── 一次查证的阶段视图（供跨模块链路复用）──────────────────────────


def unstaged_processes(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """该方案下尚未被任何已组织交接轮次收录的工序（含未稳定补录）。"""
    staged_ids = {
        pid
        for handoff in plan_rounds(int(plan["id"]))
        for pid in handoff.get("process_ids", [])
    }
    return [
        row for row in records_for_plan("restore_process", plan)
        if row["id"] not in staged_ids
    ]
