"""S4 plancore 验收测试：A32 14 场景。"""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from ctxcore.models import ModelRegistry
from ctxcore.session import SessionStore
from ctxcore.switch import SwitchOrchestrator
from plancore.executor import PlanExecutor
from plancore.planstore import PlanStore
from plancore.resolver import resolve
from plancore.resume import resume

DEFAULT_TASKS = [
    {"id": "t1", "title": "读取需求", "deps": [], "acceptance": "产出需求摘要", "fallback": "使用原始需求文本"},
    {"id": "t2", "title": "实现功能", "deps": ["t1"], "acceptance": "单测全绿", "fallback": "回退到 v1 实现"},
    {"id": "t3", "title": "验收发布", "deps": ["t2"], "acceptance": "验收报告通过", "fallback": "人工复核并暂停发布"},
]


class PlanBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.plans_dir = self.root / "plans"
        self.exec_dir = self.root / "exec"
        self.store = PlanStore(self.plans_dir)

    def tearDown(self):
        self._tmp.cleanup()

    def make_plan(self, plan_id="plan-a", title="默认计划", tasks=None, version=None, approve=True):
        doc = {"plan_id": plan_id, "title": title, "tasks": tasks or DEFAULT_TASKS}
        if version is not None:
            doc["version"] = version
        p = self.store.create(doc)
        if approve:
            p["hash"] = self.store.approve(plan_id, p["version"])
            p = self.store.get(plan_id, p["version"])
        return p

    def new_executor(self, root=None, store=None):
        return PlanExecutor(root or self.exec_dir, store=store or self.store)


class TestA32(PlanBase):
    # 1. 按版本号
    def test_a32_01_resolve_by_version(self):
        self.make_plan("alpha", "Alpha 流程", version=1)
        self.make_plan("alpha", "Alpha 流程 v2", version=2)
        plans = self.store.list()
        res = resolve("执行 alpha v2", plans)
        self.assertEqual(res["version"], 2)
        self.assertEqual(res["plan"]["plan_id"], "alpha")
        self.assertEqual(res["matched_by"], "version")
        res1 = resolve("跑一下 v1", plans)
        self.assertEqual(res1["version"], 1)
        self.assertEqual(res1["plan"]["plan_id"], "alpha")
        # 版本冲突歧义 → 给候选，只问一次
        self.make_plan("beta", "Beta 流程", version=1)
        self.make_plan("beta", "Beta 流程 v2", version=2)
        ambiguous = resolve("执行 v2", self.store.list())
        self.assertNotIn("plan", ambiguous)
        self.assertEqual(len(ambiguous["candidates"]), 2)
        self.assertIn("question", ambiguous)
        self.assertEqual({c["plan_id"] for c in ambiguous["candidates"]}, {"alpha", "beta"})
        # 指定 id 消歧精确命中
        res_beta = resolve("执行 beta v2", self.store.list())
        self.assertEqual(res_beta["plan"]["plan_id"], "beta")
        self.assertEqual(res_beta["version"], 2)

    # 2. 按 id
    def test_a32_02_resolve_by_id(self):
        self.make_plan("plan-x", "部署流程")
        self.make_plan("plan-y", "发布流程", version=1)
        self.make_plan("plan-y", "发布流程优化", version=2)
        plans = self.store.list()
        res = resolve("请执行 plan-y 计划", plans)
        self.assertEqual(res["plan"]["plan_id"], "plan-y")
        self.assertEqual(res["version"], 2)  # 未指定版本时取最新已批准版本
        self.assertEqual(res["matched_by"], "plan_id")
        self.assertTrue(res["hash"])
        res_x = resolve("plan-x", plans)
        self.assertEqual(res_x["version"], 1)
        self.assertEqual(res_x["plan"]["title"], "部署流程")

    # 3. 按名称
    def test_a32_03_resolve_by_name(self):
        self.make_plan("p1", "清理缓存")
        self.make_plan("p2", "数据库迁移")
        plans = self.store.list()
        res = resolve("请把数据库迁移跑一下", plans)
        self.assertNotIn("candidates", res)
        self.assertEqual(res["plan"]["plan_id"], "p2")
        self.assertEqual(res["matched_by"], "title")
        # 同名歧义 → 候选，只问一次
        self.make_plan("p3", "数据库迁移", version=2)
        plans = self.store.list()
        ambiguous = resolve("执行数据库迁移", plans)
        self.assertNotIn("plan", ambiguous)
        self.assertEqual(len(ambiguous["candidates"]), 2)
        self.assertIn("question", ambiguous)
        chosen = resolve("执行 p3 数据库迁移", plans)
        self.assertEqual(chosen["plan"]["plan_id"], "p3")

    # 4. 指代
    def test_a32_04_resolve_reference(self):
        p1 = self.make_plan("first", "第一个计划")
        p2 = self.make_plan("second", "第二个计划")
        # 造一个更新的草稿，不应影响「这个计划」指代
        self.make_plan("third", "第三个计划", approve=False)
        plans = self.store.list()
        res = resolve("继续这个计划", plans)
        self.assertEqual(res["plan"]["plan_id"], "second")
        self.assertEqual(res["matched_by"], "reference")
        res2 = resolve("上个计划", plans)
        self.assertEqual(res2["plan"]["plan_id"], "second")
        # 再批准一个计划后指代更新为最近已批准
        self.make_plan("fourth", "第四个计划")
        res3 = resolve("接着做", self.store.list())
        self.assertEqual(res3["plan"]["plan_id"], "fourth")
        self.assertNotEqual(p1["hash"], p2["hash"])

    # 5. 不存在/已废弃
    def test_a32_05_nonexistent_or_archived(self):
        self.make_plan("live", "在用计划")
        self.make_plan("old", "废弃计划")
        plans = self.store.list()
        missing = resolve("执行完全不存在的任务", plans)
        self.assertEqual(missing["candidates"], [])
        self.assertIn("available", missing)
        ids = {a["plan_id"] for a in missing["available"]}
        self.assertEqual(ids, {"live", "old"})
        self.assertIn("可用计划", missing["message"])
        self.assertEqual(self.store.archive("old"), 1)
        plans = self.store.list()
        res_old = resolve("执行 old", plans)
        self.assertEqual(res_old["candidates"], [])
        self.assertNotIn("old", {a["plan_id"] for a in res_old["available"]})
        self.assertIn("废弃", res_old["message"])
        res_old_v = resolve("执行 old v1", plans)
        self.assertEqual(res_old_v["candidates"], [])
        self.assertIn("废弃", res_old_v["message"])
        # 归档版本不可再批准
        with self.assertRaises(ValueError):
            self.store.approve("old", 1)

    # 6. 草稿 vs 已批准
    def test_a32_06_draft_vs_approved(self):
        v1 = self.make_plan("deploy", "部署计划", version=1)
        draft = self.make_plan(
            "deploy", "部署计划 v2 草稿", version=2, approve=False,
            tasks=[
                {"id": "n1", "title": "新步骤", "deps": [], "acceptance": "ok", "fallback": "none"},
            ],
        )
        self.assertEqual(draft["status"], "draft")
        self.assertIsNone(draft["hash"])
        plans = self.store.list()
        # 指代与名称都只命中已批准 v1
        ref = resolve("继续这个计划", plans)
        self.assertEqual(ref["plan"]["plan_id"], "deploy")
        self.assertEqual(ref["version"], 1)
        self.assertEqual(ref["plan"]["status"], "approved")
        by_name = resolve("部署计划", plans)
        self.assertEqual(by_name["version"], 1)
        # 明确指定草稿版本：不可执行，明示草稿
        res_v2 = resolve("执行 deploy v2", plans)
        self.assertNotIn("plan", res_v2)
        self.assertEqual(res_v2["candidates"], [])
        self.assertIn("草稿", res_v2["message"])
        # 批准幂等：不重复征求批准、hash 不变
        h1 = self.store.approve("deploy", 1)
        h2 = self.store.approve("deploy", 1)
        self.assertEqual(h1, h2)
        self.assertEqual(h1, v1["hash"])
        self.assertEqual(self.store.get("deploy", 1)["approval_count"], 1)
        # 执行器启动已批准计划不重复征求批准
        ex = self.new_executor()
        start1 = ex.start(self.store.get("deploy", 1), 1)
        self.assertFalse(ex.approval_required())
        start2 = ex.start(self.store.get("deploy", 1), 1)
        self.assertEqual(start1["exec_id"], start2["exec_id"])
        self.assertNotIn("approval", start1)
        # 草稿计划不可启动
        ex2 = PlanExecutor(self.root / "exec_draft")
        with self.assertRaises(ValueError):
            ex2.start(self.store.get("deploy", 2), 2)

    # 7. 执行中计划被编辑
    def test_a32_07_plan_edited_during_execution(self):
        v1 = self.make_plan("evolve", "演进计划", version=1)
        ex = self.new_executor()
        ex.start(v1, 1)
        step1 = ex.next_step()
        self.assertEqual(step1["id"], "t1")
        ex.complete("t1", {"ok": True, "acceptance_ok": True, "summary": "需求已读"})
        # 执行期间编辑计划：创建 v2 草稿
        v2 = self.make_plan(
            "evolve", "演进计划 v2", version=2, approve=False,
            tasks=[
                {"id": "n1", "title": "全新步骤", "deps": [], "acceptance": "ok", "fallback": "none"},
            ],
        )
        self.assertEqual(v2["status"], "draft")
        # 执行器继续按快照 v1 执行，不受 v2 影响
        state = ex.state()
        self.assertEqual(state["plan_hash"], v1["hash"])
        self.assertEqual([t["id"] for t in state["plan"]["tasks"]], ["t1", "t2", "t3"])
        step2 = ex.next_step()
        self.assertEqual(step2["id"], "t2")
        self.assertEqual(step2["title"], "实现功能")
        ex.complete("t2", {"ok": True, "acceptance_ok": True})
        self.assertEqual(ex.next_step()["id"], "t3")
        self.assertEqual(ex.state()["version"], 1)
        # 解析仍只命中已批准 v1
        res = resolve("继续这个计划", self.store.list())
        self.assertEqual(res["version"], 1)
        # 活跃执行期间不能换计划启动；v2 批准后也不影响当前执行
        self.store.approve("evolve", 2)
        with self.assertRaises(RuntimeError):
            ex.start(self.store.get("evolve", 2), 2)
        self.assertEqual(ex.state()["plan_hash"], v1["hash"])

    # 8. 执行中新指令冲突
    def test_a32_08_new_instruction_conflict_during_execution(self):
        plan = self.make_plan("guard", "防护计划")
        ex = self.new_executor()
        ex.start(plan, 1)
        ex.next_step()
        ex.complete("t1", {"ok": True, "acceptance_ok": True})
        # 与计划无关的新指令被视为偏离 → 立即暂停 + 三选
        res = ex.submit_instruction("把生产数据库整个删掉并清空用户数据")
        self.assertEqual(res["status"], "drift")
        self.assertTrue(res["paused"])
        labels = [o["label"] for o in res["options"]]
        self.assertEqual(labels, ["并入", "新分支", "放弃"])
        self.assertEqual(ex.summary()["status"], "paused")
        self.assertIsNone(ex.next_step())
        self.assertIsNotNone(ex.state()["pending_decision"])
        # 选择新分支 → 记录分支、恢复原计划执行
        resolved = ex.resolve_drift("新分支", note="探索性操作另开分支")
        self.assertEqual(resolved["choice"], "branch")
        self.assertEqual(resolved["status"], "running")
        self.assertEqual(len(resolved["execution"]["branches"]), 1)
        self.assertIsNone(ex.state()["pending_decision"])
        self.assertEqual(ex.next_step()["id"], "t2")
        # 计划内指令不偏离
        ok = ex.submit_instruction("继续实现功能任务")
        self.assertEqual(ok["status"], "ok")
        # 并入 / 放弃 两个分支也各可用
        drift2 = ex.submit_instruction("顺便重构整个前端框架")
        self.assertEqual(drift2["status"], "drift")
        merged = ex.resolve_drift("并入", note="范围扩展")
        self.assertEqual(merged["choice"], "merge")
        self.assertEqual(len(ex.state()["merged_actions"]), 1)
        drift3 = ex.submit_instruction("重写全部文档")
        self.assertEqual(drift3["status"], "drift")
        discarded = ex.resolve_drift("放弃")
        self.assertEqual(discarded["choice"], "discard")
        self.assertEqual(len(ex.state()["discarded_actions"]), 1)
        self.assertEqual(ex.summary()["status"], "running")

    # 9. 步骤中崩溃冷启
    def test_a32_09_crash_mid_step_cold_start(self):
        plan = self.make_plan("crash", "崩溃恢复计划")
        ex1 = self.new_executor()
        ex1.start(plan, 1)
        s1 = ex1.next_step()
        self.assertEqual(s1["id"], "t1")
        ex1.complete("t1", {"ok": True, "acceptance_ok": True, "side_effect": "read_done"})
        s2 = ex1.next_step()
        self.assertEqual(s2["id"], "t2")
        key2 = s2["idempotency_key"]
        # 模拟进程在 t2 执行中崩溃（未 complete、不清理）
        del ex1
        resumed = resume(self.exec_dir)
        summ = resumed.summary()
        self.assertEqual(summ["status"], "running")
        states = {s["id"]: s["state"] for s in summ["steps"]}
        self.assertEqual(states, {"t1": "done", "t2": "pending", "t3": "pending"})
        # 续跑从最后完成步骤之后开始，不重跑 t1
        again = resumed.next_step()
        self.assertEqual(again["id"], "t2")
        self.assertEqual(again["idempotency_key"], key2)
        resumed.complete("t2", {"ok": True, "acceptance_ok": True})
        # 幂等：重复 complete 不新增台账
        dup = resumed.complete("t2", {"ok": True, "acceptance_ok": True})
        self.assertTrue(dup.get("idempotent"))
        ledger_state = resumed.state()["ledger"]
        self.assertEqual(ledger_state["steps"]["t1"]["entries"], 1)
        self.assertEqual(ledger_state["steps"]["t2"]["entries"], 1)
        self.assertEqual(resumed.next_step()["id"], "t3")
        resumed.complete("t3", {"ok": True, "acceptance_ok": True})
        self.assertEqual(resumed.summary()["status"], "completed")

    # 10. 执行中切模型
    def test_a32_10_model_switch_during_execution(self):
        plan = self.make_plan("switch", "切换计划")
        ex = self.new_executor()
        ex.start(plan, 1)
        ex.next_step()
        ex.complete("t1", {"ok": True, "acceptance_ok": True})
        # 中途切模型（复用 S3）
        session = SessionStore(self.root / "session")
        session.append("user", "message", "执行计划中，请继续")
        session.set_meta(model="model-a")
        reg = ModelRegistry()
        reg.add({"name": "model-a", "context_window": 8000, "max_output": 1000, "tools": True,
                 "parallel_tools": True, "vision": True, "reasoning": True})
        reg.add({"name": "model-b", "context_window": 8000, "max_output": 1000, "tools": True,
                 "parallel_tools": False, "vision": False, "reasoning": False})
        receipt = SwitchOrchestrator(session, reg).switch("model-b")
        self.assertTrue(receipt["verified"])
        self.assertEqual(session.get_meta()["model"], "model-b")
        # 执行状态与台账不受切换影响，继续下一步
        state = ex.state()
        self.assertEqual(state["plan_hash"], plan["hash"])
        step2 = ex.next_step()
        self.assertEqual(step2["id"], "t2")
        ex.complete("t2", {"ok": True, "acceptance_ok": True})
        ex.complete("t3", {"ok": True, "acceptance_ok": True})
        self.assertEqual(ex.summary()["status"], "completed")
        ledger_steps = set(ex.state()["ledger"]["steps"])
        self.assertEqual(ledger_steps, {t["id"] for t in plan["tasks"]})

    # 11. 跨设备续跑
    def test_a32_11_cross_device_resume(self):
        plan = self.make_plan("sync", "同步计划")
        device_a = self.root / "device_a"
        ex_a = PlanExecutor(device_a)
        ex_a.start(plan, 1)
        s1 = ex_a.next_step()
        ex_a.complete(s1["id"], {"ok": True, "acceptance_ok": True, "summary": "done on A"})
        s2 = ex_a.next_step()
        key2 = s2["idempotency_key"]
        # 模拟设备 A 崩溃后把执行目录同步到设备 B
        device_b = self.root / "device_b"
        shutil.copytree(device_a, device_b)
        ex_b = resume(device_b)
        self.assertEqual(ex_b.summary()["plan_hash"], plan["hash"])
        self.assertEqual(ex_b.summary()["version"], 1)
        next_b = ex_b.next_step()
        self.assertEqual(next_b["id"], "t2")
        self.assertEqual(next_b["idempotency_key"], key2)
        ex_b.complete("t2", {"ok": True, "acceptance_ok": True, "summary": "done on B"})
        next_b3 = ex_b.next_step()
        self.assertEqual(next_b3["id"], "t3")
        ex_b.complete("t3", {"ok": True, "acceptance_ok": True})
        self.assertEqual(ex_b.summary()["status"], "completed")
        ls = ex_b.state()["ledger"]
        self.assertEqual(set(ls["steps"]), {"t1", "t2", "t3"})
        self.assertEqual(ls["steps"]["t1"]["entries"], 1)
        self.assertEqual(ls["steps"]["t1"]["evidence"][0]["summary"], "done on A")
        # 设备 A 原目录未被 B 的后续完成改写
        ex_a_reload = PlanExecutor(device_a)
        self.assertEqual(ex_a_reload.summary()["status"], "running")
        self.assertEqual(ex_a_reload.state()["steps"]["t2"]["state"], "running")

    # 12. 依赖阻塞
    def test_a32_12_dependency_blocked(self):
        tasks = [
            {"id": "a", "title": "准备数据", "deps": [], "acceptance": "数据就绪", "fallback": "使用缓存数据"},
            {"id": "b", "title": "训练模型", "deps": ["a"], "acceptance": "指标达标", "fallback": "沿用旧模型"},
            {"id": "c", "title": "上线服务", "deps": ["b"], "acceptance": "服务健康", "fallback": "回滚部署"},
            {"id": "d", "title": "写文档", "deps": [], "acceptance": "文档完成", "fallback": "人工补充"},
        ]
        plan = self.make_plan("deps", "依赖计划", tasks=tasks)
        ex = self.new_executor()
        ex.start(plan, 1)
        sa = ex.next_step()
        self.assertEqual(sa["id"], "a")
        fail = ex.complete("a", {"ok": True, "acceptance_ok": False, "reason": "数据校验失败"})
        self.assertFalse(fail["ok"])
        self.assertEqual(fail["fallback"], "使用缓存数据")
        # b/c 依赖阻塞，d 独立可执行
        sd = ex.next_step()
        self.assertEqual(sd["id"], "d")
        ex.complete("d", {"ok": True, "acceptance_ok": True})
        self.assertIsNone(ex.next_step())
        summ = ex.summary()
        blocked = {b["step_id"]: b for b in summ["blocked"]}
        self.assertIn("b", blocked)
        self.assertIn("c", blocked)
        self.assertEqual(blocked["b"]["blocking"], ["a"])
        self.assertTrue(blocked["b"]["fallback"])
        self.assertEqual(blocked["b"]["fallback"], "沿用旧模型")
        self.assertEqual(blocked["c"]["blocking"], ["b"])
        self.assertEqual(blocked["c"]["fallback"], "回滚部署")
        self.assertEqual(summ["steps"][1]["state"], "blocked")
        self.assertIsNotNone(ex.state()["last_fallback"])

    # 13. 验收不过
    def test_a32_13_acceptance_fails(self):
        plan = self.make_plan("accept", "验收计划")
        ex = self.new_executor()
        ex.start(plan, 1)
        step = ex.next_step()
        self.assertEqual(step["id"], "t1")
        res = ex.complete(
            "t1",
            {"ok": True, "acceptance_ok": False, "acceptance": "验收失败：缺少需求摘要", "by": "验收器"},
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "failed")
        self.assertTrue(res["fallback_required"])
        self.assertEqual(res["fallback"], "使用原始需求文本")
        self.assertIn("使用原始需求文本", res["message"])
        state = ex.state()
        self.assertEqual(state["steps"]["t1"]["state"], "failed")
        self.assertEqual(state["ledger"]["steps"]["t1"]["status"], "failed")
        self.assertEqual(state["ledger"]["steps"]["t1"]["entries"], 1)
        self.assertFalse(state["ledger"]["steps"]["t1"]["evidence"][0]["acceptance_ok"])
        # 无 fallback 的步骤失败仍明示
        tasks2 = [{"id": "x", "title": "无兜底步骤", "deps": [], "acceptance": "通过", "fallback": ""}]
        plan2 = self.make_plan("accept2", "无兜底计划", tasks=tasks2)
        ex2 = PlanExecutor(self.root / "exec2")
        ex2.start(plan2, 1)
        ex2.next_step()
        res2 = ex2.complete("x", {"ok": False, "reason": "boom"})
        self.assertFalse(res2["ok"])
        self.assertIn("无 fallback", res2["fallback"])
        self.assertIn("人工", res2["message"])
        # 台账与计划任务一一对应（无额外虚构步骤）
        self.assertEqual(set(ex.state()["ledger"]["steps"]), {"t1"})

    # 14. 取消/暂停/恢复
    def test_a32_14_pause_resume_cancel(self):
        plan = self.make_plan("control", "控制计划")
        ex = self.new_executor()
        ex.start(plan, 1)
        ex.next_step()
        ex.complete("t1", {"ok": True, "acceptance_ok": True})
        p = ex.pause()
        self.assertEqual(p["status"], "paused")
        self.assertIsNone(ex.next_step())
        # 暂停状态持久化，冷启仍是暂停
        reloaded = PlanExecutor(self.exec_dir)
        self.assertEqual(reloaded.summary()["status"], "paused")
        self.assertIsNone(reloaded.next_step())
        r = reloaded.resume()
        self.assertEqual(r["status"], "running")
        step2 = reloaded.next_step()
        self.assertEqual(step2["id"], "t2")
        reloaded.complete("t2", {"ok": True, "acceptance_ok": True})
        c = reloaded.cancel()
        self.assertEqual(c["status"], "cancelled")
        self.assertIsNone(reloaded.next_step())
        with self.assertRaises(RuntimeError):
            reloaded.resume()
        # 取消幂等且持久化
        self.assertEqual(reloaded.cancel()["status"], "cancelled")
        cold = PlanExecutor(self.exec_dir)
        self.assertEqual(cold.summary()["status"], "cancelled")
        self.assertIsNone(cold.next_step())
        ls = reloaded.state()["ledger"]
        self.assertEqual(set(ls["steps"]), {"t1", "t2"})
        self.assertEqual(reloaded.summary()["steps"][2]["state"], "pending")


if __name__ == "__main__":
    unittest.main()
