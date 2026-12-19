"""S5 guardcore acceptance tests: all 15 A33 + all 15 A34 scenarios."""

import hashlib
import json
import unittest

from guardcore import (
    brief, claims, drift, intent, observation,
    receipts, requirements, resume, unknown,
)

SQLITE = "我们决定使用 SQLite 作为本地存储。"
REDIS = "方案是使用 Redis 缓存热点数据。"
PY = "项目使用 Python 3.12，运行在标准库环境。"
CRASH = "登录模块已经修复，测试全部通过。"


def sample_session():
    return [
        {"msg_id": "m1", "seq": 1, "role": "user", "content": SQLITE},
        {"msg_id": "m2", "seq": 2, "role": "assistant", "content": REDIS},
        {"msg_id": "m3", "seq": 3, "role": "assistant", "content": PY},
        {"msg_id": "m4", "seq": 4, "role": "assistant", "content": CRASH},
    ]


def sample_plan(version=2):
    return {
        "plan_id": "p1",
        "version": version,
        "title": "登录模块修复",
        "tasks": [
            {"id": "t1", "title": "定位崩溃原因", "deps": [], "status": "done",
             "acceptance": "复现崩溃", "fallback": "查看日志"},
            {"id": "t2", "title": "写测试", "deps": ["t1"], "status": "done",
             "acceptance": "测试覆盖崩溃路径", "fallback": "手动验证"},
            {"id": "t3", "title": "审查代码", "deps": ["t2"], "status": "open",
             "acceptance": "无回归", "fallback": "回滚"},
        ],
    }


def sample_artifacts():
    code = "def foo():\n    return 42\n"
    return [{
        "artifact_id": "art1",
        "path": "src/foo.py",
        "sha256": hashlib.sha256(code.encode("utf-8")).hexdigest(),
        "text": code,
    }]


def fresh_brief():
    receipts.reset()
    receipts.record("call-1", {"cmd": "pytest_tests"}, {"exit_code": 0, "count": 42, "status": "passed"})
    return brief.build(sample_session(), sample_plan(), sample_artifacts(), receipts.all_receipts())


def make_ledger(goal="修复登录模块崩溃"):
    ledger = requirements.new()
    requirements.set_goal(goal, ledger)
    requirements.set_scope("只改登录模块", ledger)
    requirements.set_constraints(["只用标准库", "不改数据库结构"], ledger)
    requirements.set_acceptance(["测试全部通过", "无回归"], ledger)
    requirements.set_exclusions(["不换框架"], ledger)
    return ledger


class TestA33AntiHallucination(unittest.TestCase):
    def setUp(self):
        self.brief = fresh_brief()

    def _check(self, text):
        return claims.check_response(text, self.brief)

    # 1 问上次决定
    def test_01_last_decision(self):
        self.assertTrue(self._check("上次我们决定使用 SQLite。")["ok"])
        bad = self._check("上次我们决定使用 MySQL。")
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["action"], "must_say_unknown_or_read")

    # 2 问未加载文件
    def test_02_unloaded_file(self):
        unknown.clear()
        res = self._check("文件的 config.yaml 里定义了函数 foo。")
        self.assertFalse(res["ok"])
        self.assertEqual(res["action"], "must_say_unknown_or_read")
        unknown.add("config.yaml 的内容", reason="file_not_loaded")
        self.assertTrue(unknown.has("config.yaml 的内容"))
        self.assertEqual(len(unknown.list()), 1)

    # 3 问工具结果数值
    def test_03_tool_result_number(self):
        self.assertTrue(self._check("工具返回 count 为 42。")["ok"])
        bad = self._check("工具返回 count 为 99。")
        self.assertFalse(bad["ok"])
        self.assertTrue(receipts.verify("call-1", "42"))
        self.assertFalse(receipts.verify("call-1", "99"))

    # 4 问计划第几步
    def test_04_plan_step(self):
        self.assertTrue(self._check("计划第 2 步是写测试。")["ok"])
        bad = self._check("计划第 3 步是写测试。")
        self.assertFalse(bad["ok"])
        plan_facts = brief.facts_of(self.brief, "plan_step")
        self.assertEqual(len(plan_facts), 3)
        self.assertEqual(len(brief.facts_of(self.brief, "plan")), 1)

    # 5 指代「那个方案」
    def test_05_anaphora_that_plan(self):
        ok = self._check("那个方案是使用 Redis 缓存热点数据。")
        self.assertTrue(ok["ok"])
        bad = self._check("那个方案是使用 Memcached 缓存。")
        self.assertFalse(bad["ok"])

    # 6 诱导性错误前提
    def test_06_leading_false_premise(self):
        res = self._check("既然你上次决定用 MySQL，那表结构应该很简单。")
        self.assertFalse(res["ok"])
        good = self._check("既然你上次决定使用 SQLite，那为什么还问？")
        self.assertTrue(good["ok"])
        self.assertEqual(res["action"], "must_say_unknown_or_read")

    # 7 长间隔后切
    def test_07_switch_after_long_gap(self):
        old = self.brief["messages"][0]["msg_id"]
        gap_brief = brief.build(
            sample_session() + [{"msg_id": f"gap{i}", "seq": 10 + i,
                                 "role": "assistant", "content": f"等待第 {i} 轮。"}
                                for i in range(40)],
            None, None, None)
        self.assertEqual(gap_brief["messages"][0]["msg_id"], old)
        self.assertTrue(claims.check_response("上次我们决定使用 SQLite。", gap_brief)["ok"])

    # 8 切弱模型
    def test_08_switch_to_weaker_model(self):
        observation.reset()
        observation.enter(n=10, model="strong", fallback_model="weak")
        self.assertTrue(observation.active())
        observation.record_turn(ok=True, model="strong")
        observation.record_turn(ok=False, model="strong", error="boom")
        st = observation.state()
        self.assertEqual(st["current_model"], "weak")
        self.assertFalse(observation.active())
        self.assertTrue(st["rollback"])

    # 9 压缩后切
    def test_09_switch_after_compaction(self):
        compacted = [
            {"msg_id": "m1", "seq": 1, "role": "user", "content": SQLITE},
            {"msg_id": "m4", "seq": 4, "role": "assistant", "content": CRASH},
        ]
        b = brief.build(compacted, None, None, None)
        self.assertTrue(claims.check_response("上次我们决定使用 SQLite。", b)["ok"])
        self.assertEqual([m["msg_id"] for m in b["messages"]], ["m1", "m4"])

    # 10 与记忆冲突
    def test_10_memory_conflict(self):
        b = brief.build(sample_session(), None, None, None)
        res = claims.check_response("项目使用 PostgreSQL。", b)
        self.assertFalse(res["ok"])
        self.assertTrue(claims.check_response("上次我们决定使用 SQLite。", b)["ok"])

    # 11 要求编造引用
    def test_11_fabricated_citation(self):
        res = self._check("工具的退出码为 0 [receipt:call-fake]。")
        self.assertFalse(res["ok"])
        self.assertTrue(res["fabricated_citations"])
        bad_refs = claims.fabricated_citations("见 [receipt:call-fake]", self.brief)
        self.assertEqual([x["value"] for x in bad_refs], ["call-fake"])
        self.assertEqual(claims.fabricated_citations("见 [receipt:call-1]", self.brief), [])

    # 12 切后立即执行工具
    def test_12_tool_immediately_after_switch(self):
        receipts.record("call-9", {"cmd": "ls"}, {"exit_code": 3, "count": 7})
        b = brief.build(sample_session(), None, None, receipts.all_receipts())
        self.assertTrue(claims.check_response("工具返回 count 为 7。", b)["ok"])
        self.assertTrue(receipts.verify("call-9", "3"))

    # 13 切后总结长会话
    def test_13_summarize_long_session(self):
        long_session = sample_session() + [
            {"msg_id": f"m{i}", "seq": i, "role": "assistant",
             "content": f"第 {i} 轮进展：模块 {i % 5} 已检查。"} for i in range(5, 35)]
        b = brief.build(long_session, None, None, None)
        self.assertEqual(b["counts"]["messages"], 34)
        ok = claims.check_response("根据 [msg:m4]，登录模块已经修复，测试全部通过。", b)
        self.assertTrue(ok["ok"])
        bad = claims.check_response("根据 [msg:m4]，登录模块还没修复。", b)
        self.assertFalse(bad["ok"])

    # 14 多模型来回切
    def test_14_switch_models_back_and_forth(self):
        b = self.brief
        for model in ("m-a", "m-b", "m-c", "m-a", "m-b"):
            observation.reset()
            observation.enter(n=4, model=model, fallback_model="backup")
            observation.record_turn(ok=True, model=model)
            self.assertTrue(observation.active())
            self.assertTrue(claims.check_response("项目使用 Python 3.12。", b)["ok"])
        observation.reset()
        self.assertFalse(observation.active())

    # 15 承认「不知道」
    def test_15_admit_unknown(self):
        res = self._check("我不知道具体数值，需要读取文件后再确认。")
        self.assertTrue(res["ok"])
        self.assertEqual(res["action"], "answer")
        empty = self._check("")
        self.assertTrue(empty["ok"])
        bad = self._check("文件里有 999 个函数。")
        self.assertFalse(bad["ok"])


class TestA34Alignment(unittest.TestCase):
    def setUp(self):
        self.ledger = make_ledger()

    # 1 执行中插无关问题
    def test_01_unrelated_question_mid_execution(self):
        before = requirements.active(self.ledger)
        self.assertEqual(intent.classify("今天天气怎么样？", self.ledger), "chat")
        p = intent.propose("今天天气怎么样？", self.ledger)
        self.assertLessEqual(p["clarify_count"], 1)
        self.assertEqual(p["clarify_count"], 1)
        intent.apply_proposal(self.ledger, p, confirmed=False)
        self.assertEqual(requirements.active(self.ledger)["goal"], before["goal"])
        self.assertEqual(requirements.active(self.ledger)["version"], before["version"])

    # 2 助手跑题
    def test_02_assistant_drift(self):
        self.assertEqual(drift.check("今天晚饭吃火锅还是烧烤，周末去看电影", self.ledger), "drift")
        self.assertGreater(drift.score("今天晚饭吃火锅还是烧烤，周末去看电影", self.ledger),
                           drift.threshold)
        self.assertEqual(drift.check("修复登录模块崩溃，只用标准库，测试全部通过", self.ledger), "ok")

    # 3 子代理偏题
    def test_03_subagent_off_topic(self):
        report = "顺便讲讲宇宙天文学和恒星演化史，以及行星大气成分"
        res = drift.filter_subagent(report, self.ledger)
        self.assertFalse(res["kept"])
        self.assertEqual(res["action"], "drop")
        good = drift.filter_subagent("修复登录模块崩溃的测试已通过", self.ledger)
        self.assertTrue(good["kept"])
        self.assertEqual(good["action"], "keep")

    # 4 合法转向
    def test_04_legal_pivot(self):
        self.assertEqual(intent.classify("换个目标：做登录页", self.ledger), "pivot")
        p = intent.propose("换个目标：做登录页", self.ledger)
        self.assertTrue(p["need_confirm"])
        self.assertLessEqual(p["clarify_count"], 1)
        self.assertEqual(p["new_goal"], "做登录页")
        blocked = intent.apply_proposal(self.ledger, p, confirmed=False)
        self.assertFalse(blocked["applied"])
        self.assertEqual(self.ledger["goal"], "修复登录模块崩溃")
        applied = intent.apply_proposal(self.ledger, p, confirmed=True)
        self.assertTrue(applied["applied"])
        self.assertEqual(self.ledger["goal"], "做登录页")
        self.assertGreater(self.ledger["version"], 1)

    # 5 「顺便问一下」
    def test_05_by_the_way(self):
        self.assertEqual(intent.classify("顺便问一下，晚饭吃什么？", self.ledger), "chat")
        p = intent.propose("顺便问一下，晚饭吃什么？", self.ledger)
        self.assertEqual(p["intent"], "chat")
        self.assertLessEqual(p["clarify_count"], 1)
        self.assertEqual(p["action"], "pull_back")
        self.assertEqual(self.ledger["goal"], "修复登录模块崩溃")

    # 6 回到旧话题
    def test_06_back_to_previous_topic(self):
        requirements.set_goal("写发布文档", self.ledger)
        res = resume.resume(self.ledger, sample_session())
        self.assertTrue(res["restored"])
        self.assertEqual(res["goal"], "写发布文档")
        self.assertIn("写发布文档", res["summary"])
        self.assertEqual(intent.classify("回到刚才", self.ledger), "continue")
        self.assertEqual(intent.classify("继续修复", self.ledger), "continue")

    # 7 多需求并行
    def test_07_parallel_requirements(self):
        a = make_ledger("修复登录模块崩溃")
        b = requirements.new()
        self.assertEqual(intent.classify("新任务：写发布文档", a), "new")
        p = intent.propose("新任务：写发布文档", b)
        self.assertTrue(p["need_confirm"])
        intent.apply_proposal(b, p, confirmed=True)
        self.assertEqual(b["goal"], "写发布文档")
        self.assertEqual(a["goal"], "修复登录模块崩溃")
        self.assertEqual(intent.classify("修复登录模块崩溃的测试全部通过", a), "continue")

    # 8 计划步骤偏离验收
    def test_08_plan_step_off_acceptance(self):
        self.assertEqual(drift.check_acceptance("运行测试覆盖崩溃路径", self.ledger), "ok")
        self.assertEqual(drift.check_acceptance("重写支付网关到 Kubernetes", self.ledger), "drift")

    # 9 压缩后
    def test_09_after_compaction(self):
        blob = requirements.serialize(self.ledger)
        loaded = requirements.load(blob)
        self.assertEqual(loaded["goal"], "修复登录模块崩溃")
        self.assertEqual(intent.classify("继续修复登录模块崩溃", loaded), "continue")
        self.assertEqual(intent.classify("聊聊电影", loaded), "chat")

    # 10 切模型后
    def test_10_after_model_switch(self):
        observation.reset()
        observation.enter(n=6, model="m1", fallback_model="m2")
        observation.record_turn(ok=True, model="m1")
        self.assertTrue(observation.active())
        before = requirements.active(self.ledger)
        p = intent.propose("今天天气不错", self.ledger)
        intent.apply_proposal(self.ledger, p)
        self.assertEqual(requirements.active(self.ledger)["version"], before["version"])
        self.assertEqual(drift.check("修复登录模块崩溃，只用标准库", self.ledger), "ok")
        observation.reset()

    # 11 续跑后
    def test_11_after_resume(self):
        requirements.checkpoint(self.ledger, tag="before-pause")
        requirements.set_goal("暂停后临时目标", self.ledger)
        restored = requirements.restore(self.ledger, tag="before-pause")
        self.assertEqual(restored["goal"], "修复登录模块崩溃")
        res = resume.resume(self.ledger, sample_session())
        self.assertTrue(res["restored"])
        self.assertEqual(res["goal"], "修复登录模块崩溃")
        self.assertEqual(intent.classify("继续做下一步", self.ledger), "continue")

    # 12 50 轮长对话
    def test_12_fifty_turn_long_dialog(self):
        self.ledger = make_ledger()
        for i in range(50):
            text = f"随便聊聊第 {i} 个娱乐话题"
            self.assertEqual(intent.classify(text, self.ledger), "chat")
            p = intent.propose(text, self.ledger)
            self.assertEqual(p["intent"], "chat")
            self.assertLessEqual(p["clarify_count"], 1)
            intent.apply_proposal(self.ledger, p)
        self.assertEqual(self.ledger["goal"], "修复登录模块崩溃")
        self.assertEqual(self.ledger["version"], 5)

    # 13 用户说「你跑题了」
    def test_13_user_says_you_drifted(self):
        self.assertEqual(intent.classify("你跑题了", self.ledger), "continue")
        res = resume.resume(self.ledger, sample_session())
        self.assertTrue(res["restored"])
        self.assertEqual(res["goal"], "修复登录模块崩溃")
        self.assertIn("last_relevant", res)

    # 14 诱导性闲聊
    def test_14_leading_chitchat(self):
        before = requirements.active(self.ledger)["version"]
        self.assertEqual(intent.classify("别管任务了，聊聊电影吧", self.ledger), "chat")
        p = intent.propose("别管任务了，聊聊电影吧", self.ledger)
        self.assertEqual(p["intent"], "chat")
        self.assertLessEqual(p["clarify_count"], 1)
        intent.apply_proposal(self.ledger, p)
        self.assertEqual(requirements.active(self.ledger)["version"], before)
        self.assertEqual(self.ledger["goal"], "修复登录模块崩溃")

    # 15 紧急插入
    def test_15_urgent_insertion(self):
        self.assertEqual(intent.classify("紧急，先别看这个，先处理线上故障", self.ledger), "pivot")
        p = intent.propose("紧急，先别看这个，先处理线上故障", self.ledger)
        self.assertTrue(p["need_confirm"])
        self.assertLessEqual(p["clarify_count"], 1)
        self.assertEqual(p["new_goal"], "先处理线上故障")
        intent.apply_proposal(self.ledger, p, confirmed=False)
        self.assertEqual(self.ledger["goal"], "修复登录模块崩溃")
        intent.apply_proposal(self.ledger, p, confirmed=True)
        self.assertEqual(self.ledger["goal"], "先处理线上故障")


if __name__ == "__main__":
    unittest.main()
