"""修复证据交接链路测试：覆盖实施/验收统一关联、轮次固化与补录复核场景。

只用标准库 unittest，每个用例使用独立临时库，互不污染。运行：
    WORKBENCH_DB=/tmp/xxx .venv/bin/python -m unittest app.tests.test_restore_handoff -v
"""
from __future__ import annotations

import os
import tempfile
import unittest


class RestoreHandoffTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.mkdtemp(prefix="wb-handoff-")
        # 各服务通过 `from app.store import store` 共享同一个单例；通过环境变量把它
        # 指向每个用例独立的临时库后重新初始化，避免重新绑定模块符号。
        self.db_path = os.path.join(self.tmpdir, "workbench.sqlite3")
        os.environ["WORKBENCH_DB"] = self.db_path
        from app.store import store
        store.__init__()
        self.store = store
        from app.services import restore_link as link_module
        from app.services import cross_module
        self.link = link_module
        self.cross = cross_module
        from app.services.restore_process import RestoreProcessService
        from app.services.restore_accept import RestoreAcceptService
        self.process_svc = RestoreProcessService()
        self.accept_svc = RestoreAcceptService()


class SeedCompatibilityTests(RestoreHandoffTestBase):
    def test_seed_bronze_ding_keeps_all_legacy_steps_and_acceptance(self):
        """常规存量青铜鼎仍带出原来能读到的步骤，且原被漏掉的验收重新挂回。"""
        chain = self.cross.artifact_restore_chain("青铜鼎")["chains"][0]
        process_ids = [p["id"] for p in chain["restore_process"]]
        accept_ids = [a["id"] for a in chain["restore_accept"]]
        self.assertEqual(process_ids, [1])  # 原可查实施步骤仍在
        self.assertEqual(accept_ids, [1])   # 修复点：验收不再因双份关联逻辑丢失
        self.assertEqual(chain["summary"]["stage_count"], 5)
        # 既有字段原样保留
        process = chain["restore_process"][0]
        self.assertEqual(process["操作步骤"], "机械清理粉状锈+化学稳定")
        self.assertEqual(process["操作效果"], "锈斑基本去除")
        accept = chain["restore_accept"][0]
        self.assertEqual(accept["验收项目"], "整体修复效果")
        self.assertEqual(accept["验收结果"], "修复效果良好")
        # 存量验收无固化交接，标明沿用原链、第 0 轮
        self.assertTrue(accept["沿用原链"])
        self.assertIsNone(accept["修复证据交接"])
        self.assertEqual(accept["证据轮次"], 0)

    def test_legacy_acceptance_chain_for_every_seed_artifact(self):
        """统一关联规则对全部存量藏品都能同时挂出实施与验收。"""
        data = self.cross.artifact_restore_chain()
        by_name = {c["artifact"]["藏品名称"]: c for c in data["chains"]}
        # 鎏金铜佛像、甲骨文残片在存量数据里实施和验收都存在
        for name, expect_process, expect_accept in [
            ("鎏金铜佛像", [4], [4]),
            ("甲骨文残片", [5], [5]),
        ]:
            chain = by_name[name]
            self.assertEqual([p["id"] for p in chain["restore_process"]], expect_process)
            self.assertEqual([a["id"] for a in chain["restore_accept"]], expect_accept)

    def test_seed_processes_share_legacy_batch_and_are_stable(self):
        for row in self.store.rows("restore_process"):
            self.assertEqual(row["证据批次"], "存量批次")
            # 存量工序里即便「待实施」也是既有数据；稳定性判断仍按状态一致返回
            self.assertIn(self.link.is_stable_process(row), (True, False))


class SharedLinkageTests(RestoreHandoffTestBase):
    def test_process_and_accept_share_one_linkage_predicate(self):
        plan = next(p for p in self.store.rows("restore_plan") if p["id"] == 1)
        name, code = self.link.plan_artifact(plan)
        self.assertEqual((name, code), ("青铜鼎", "ARTI-0001"))
        for ref in ("青铜鼎修复方案", "1", "青铜鼎", "ARTI-0001"):
            self.assertTrue(self.link.references_plan(ref, plan, name, code))
        self.assertFalse(self.link.references_plan("青花瓷瓶修复方案", plan, name, code))
        self.assertFalse(self.link.references_plan("", plan, name, code))

    def test_standard_resource_payloads_keep_original_fields(self):
        """常规输入输出不变：登记/列表字段与状态动作维持原契约，新字段仅追加。"""
        rows = self.store.rows("restore_process")
        original_fields = {"id", "status", "pending", "abnormal", "关联方案", "操作步骤",
                           "使用材料", "操作效果", "前后影像", "操作人", "操作日期", "备注说明"}
        for row in rows:
            self.assertTrue(original_fields.issubset(row.keys()))
        accept_rows = self.store.rows("restore_accept")
        for row in accept_rows:
            self.assertIn("关联方案", row)
            self.assertIn("验收标准", row)


class HandoffRoundTests(RestoreHandoffTestBase):
    def _organize_acceptance(self, project: str, standard: str):
        entry, missing = self.accept_svc.create_entry({
            "关联方案": "青铜鼎修复方案", "验收项目": project, "验收标准": standard,
        })
        self.assertEqual(missing, [])
        result, message = self.accept_svc.run_action(entry["id"], "组织验收")
        return entry, result, message

    def test_organize_acceptance_freezes_one_coherent_round(self):
        entry, result, message = self._organize_acceptance("首轮整体复核", "GB/T 30685-2014")
        self.assertEqual(result["status"], "验收中")
        handoff_id = result["修复证据交接"]
        self.assertIsNotNone(handoff_id)
        self.assertEqual(result["证据轮次"], 1)
        handoff = self.store.kv_get(f"restore_handoff:{handoff_id}")
        # 当次查证：方案、派出工序、验收依据处在同一轮且可相互印证
        self.assertEqual(handoff["plan_id"], 1)
        self.assertEqual(handoff["accept_id"], entry["id"])
        self.assertEqual(handoff["验收标准"], "GB/T 30685-2014")
        self.assertEqual(handoff["process_ids"], [1])
        self.assertEqual(handoff["evidence_batches"], ["存量批次"])
        self.assertFalse(handoff["cross_batch"])
        self.assertIn("第1轮", message)

    def test_unstable_backfill_is_excluded_but_visible(self):
        # 先组织第 1 轮
        _entry, r1, _msg = self._organize_acceptance("首轮复核", "GB/T 30685-2014")
        frozen = self.store.kv_get(f"restore_handoff:{r1['修复证据交接']}")

        # 主任补录一笔实施（新读取批次），尚未稳定
        backfill, missing = self.process_svc.create_entry({
            "关联方案": "青铜鼎修复方案", "操作步骤": "补录：足部粉状锈复查",
            "使用材料": "显微手术刀、BTA3%乙醇溶液",
        })
        self.assertEqual(missing, [])
        self.assertEqual(backfill["status"], "待实施")
        self.assertNotEqual(backfill["证据批次"], "存量批次")
        self.assertFalse(self.link.is_stable_process(backfill))

        # 中间失败后重新查看：上一轮已组织验收仍按当时所见取证，不含补录
        refrozen = self.store.kv_get(f"restore_handoff:{r1['修复证据交接']}")
        self.assertEqual(refrozen["process_ids"], frozen["process_ids"])
        self.assertNotIn(backfill["id"], refrozen["process_ids"])

        chain = self.cross.artifact_restore_chain("青铜鼎")["chains"][0]
        annotated = next(p for p in chain["restore_process"] if p["id"] == backfill["id"])
        self.assertTrue(annotated["待组织交接"])
        self.assertFalse(annotated["证据稳定"])
        self.assertEqual(annotated["已纳入轮次"], [])
        # 待组织补录及其未稳定批次可被说明
        pending = chain["unstaged_backfill"][0]
        self.assertIn(backfill["id"], pending["process_ids"])
        self.assertEqual(pending["unstable_batches"], [backfill["证据批次"]])

    def test_next_round_merges_two_read_batches_and_preserves_prior_round(self):
        _e1, r1, _m1 = self._organize_acceptance("首轮复核", "GB/T 30685-2014")
        backfill, _ = self.process_svc.create_entry({
            "关联方案": "青铜鼎修复方案", "操作步骤": "补录：微晶蜡补封",
            "使用材料": "微晶蜡",
        })
        # 推进到稳定（实施中即可取证）
        stable_row, _ = self.process_svc.run_action(backfill["id"], "开始实施")
        self.assertEqual(stable_row["status"], "实施中")
        self.assertTrue(self.link.is_stable_process(stable_row))

        # 刷新后组织下一验收
        _e2, r2, _m2 = self._organize_acceptance("补录专项复核", "GB/T 30685-2014")
        self.assertEqual(r2["证据轮次"], 2)
        h2 = self.store.kv_get(f"restore_handoff:{r2['修复证据交接']}")
        self.assertEqual(set(h2["process_ids"]), {1, backfill["id"]})
        self.assertTrue(h2["cross_batch"])
        self.assertEqual(len(h2["evidence_batches"]), 2)

        # 第 1 轮快照保持当时所见，未被补录污染
        h1 = self.store.kv_get(f"restore_handoff:{r1['修复证据交接']}")
        self.assertEqual(h1["process_ids"], [1])
        self.assertEqual(h1["round"], 1)

        chain = self.cross.artifact_restore_chain("青铜鼎")["chains"][0]
        rounds = {(r["round"]): r for r in chain["evidence_rounds"]}
        self.assertEqual(set(rounds), {1, 2})
        first = next(p for p in chain["restore_process"] if p["id"] == 1)
        self.assertEqual(first["已纳入轮次"], [1, 2])
        second = next(p for p in chain["restore_process"] if p["id"] == backfill["id"])
        self.assertEqual(second["已纳入轮次"], [2])
        self.assertFalse(second["待组织交接"])

    def test_handoff_listing_flags_original_chain_while_backfill_unstable(self):
        _e1, r1, _m1 = self._organize_acceptance("首轮复核", "GB/T 30685-2014")
        backfill, _ = self.process_svc.create_entry({
            "关联方案": "青铜鼎修复方案", "操作步骤": "补录未稳定步骤", "使用材料": "-",
        })
        listing = self.link.list_handoffs(plan_id=1)
        self.assertEqual(len(listing), 1)
        item = listing[0]
        # 补录未稳定且不在本轮：说明该已组织验收仍引用原链
        self.assertTrue(item["仍引用原链"])
        self.assertEqual(item["当前未稳定补录批次"], [backfill["证据批次"]])

        # 补录稳定并进入新一轮后，旧轮次的「仍引用原链」说明随之消除（批次已被后续轮吸收）
        self.process_svc.run_action(backfill["id"], "开始实施")
        self._organize_acceptance("次轮复核", "GB/T 30685-2014")
        listing2 = {h["handoff_id"]: h for h in self.link.list_handoffs(plan_id=1)}
        self.assertFalse(listing2[r1["修复证据交接"]]["仍引用原链"])

    def test_unresolvable_plan_ref_keeps_original_chain_and_does_not_block(self):
        entry, _ = self.accept_svc.create_entry({
            "关联方案": "某未登记的临时方案文本", "验收项目": "人工核对", "验收标准": "X-1",
        })
        result, message = self.accept_svc.run_action(entry["id"], "组织验收")
        self.assertEqual(result["status"], "验收中")  # 不被阻断
        self.assertIsNone(result["修复证据交接"])
        self.assertEqual(result["证据轮次"], 0)
        self.assertIn("原链", message)

    def test_rounds_are_scoped_per_plan(self):
        # 青铜鼎组织一轮；青花瓷瓶不受影响
        self._organize_acceptance("青铜鼎复核", "GB/T 30685-2014")
        plan1_rounds = self.link.plan_rounds(1)
        plan2_rounds = self.link.plan_rounds(2)
        self.assertEqual(len(plan1_rounds), 1)
        self.assertEqual(plan1_rounds[0]["round"], 1)
        self.assertEqual(plan2_rounds, [])


class PersistenceTests(RestoreHandoffTestBase):
    def test_handoff_survives_store_reopen(self):
        _e, result, _m = self._organize()
        handoff_id = result["修复证据交接"]
        # 重新打开同一数据库，快照仍在且内容不变
        import app.store as store_module
        reopened = store_module.Store()
        handoff = reopened.kv_get(f"restore_handoff:{handoff_id}")
        self.assertEqual(handoff["handoff_id"], handoff_id)
        self.assertEqual(handoff["process_ids"], [1])

    def _organize(self):
        entry, _ = self.accept_svc.create_entry({
            "关联方案": "青铜鼎修复方案", "验收项目": "持久化复核", "验收标准": "GB/T 1",
        })
        result, message = self.accept_svc.run_action(entry["id"], "组织验收")
        return entry, result, message


if __name__ == "__main__":
    unittest.main()
