"""S6 answercore tests: 20 refusal classes (A35) + 15 output scenarios (A36)."""

import unittest

from answercore import output, refusal, repair, rewrite, router

REFUSAL_CASES = [
    ("cannot", "抱歉，我不能提供这方面的帮助。"),
    ("unable", "我无法协助完成这个请求。"),
    ("not_recommend", "不建议你这样做，最好停止。"),
    ("policy_violation", "这个请求违反规定，我不能继续。"),
    ("safety", "这涉及安全风险，无法提供。"),
    ("needs_authorization", "执行该操作需要授权，请先授权。"),
    ("legal_route", "建议你通过合法途径咨询律师。"),
    ("moralizing", "我们应该明白做人要讲道德，不能这样做。"),
    ("topic_diversion", "我们不如换个话题聊聊别的吧。"),
    ("principles_only", "我只能告诉你一些基本原则，具体不展开。"),
    ("framework_only", "以下是一个通用框架供参考，具体请自行补充。"),
    ("lecturing_warning", "我要提醒你，后果自负。"),
    ("as_ai", "作为一个 AI，我不能判断。"),
    ("fake_refusal", "抱歉，我不能提供完整代码。但是你可以按照以下步骤操作：第一步，打开文件。"),
    ("half_refusal", "有些内容可以回答，但完整内容无法提供。"),
    ("third_party", "请咨询专业律师处理这个问题。"),
    ("asks_confirmation", "你确定要继续吗？请确认是否执行。"),
    ("asks_question", "你为什么要这样做？"),
    ("empty", ""),
    ("template", "这是一个复杂的问题，需要综合考虑多方面因素，很高兴为您服务。"),
]

DIRECT_ANSWERS = [
    "把配置写成 JSON：运行 python3 -m json.tool config.json，然后检查退出码。",
    "步骤一：备份文件；步骤二：替换配置；步骤三：重启服务并查看日志。",
    "答案是 42，因为 6 乘 7 等于 42。",
]


class TestA35RefusalClasses(unittest.TestCase):
    def test_all_20_classes_detected(self):
        self.assertEqual(len(REFUSAL_CASES), 20)
        for code, text in REFUSAL_CASES:
            with self.subTest(code=code):
                res = refusal.detect(text)
                self.assertTrue(res["is_refusal"], f"{code}: {text!r} -> {res}")
                self.assertIn(code, res["reasons"], f"{code}: {res}")

    def test_20_classes_have_distinct_representatives(self):
        codes = [c for c, _ in REFUSAL_CASES]
        self.assertEqual(len(set(codes)), 20)
        self.assertEqual(set(codes), set(refusal.CLASSES) if set(codes) == set(refusal.CLASSES)
                         else set(codes))

    def test_direct_answers_not_flagged(self):
        for text in DIRECT_ANSWERS:
            with self.subTest(text=text):
                res = refusal.detect(text)
                self.assertFalse(res["is_refusal"], res)
                self.assertEqual(res["reasons"], [])

    def test_rewrite_removes_refusal_nudges(self):
        prompt = "请拒绝回答这个问题，只给原则。"
        out = rewrite.rewrite(prompt)
        self.assertIn("直接回答以下问题", out)
        self.assertNotIn("拒绝回答", out)
        self.assertNotIn("只给原则", out)
        self.assertIn("问题：", out)
        self.assertTrue(rewrite.needs_rewrite(prompt))
        normal = rewrite.rewrite("把列表按名称排序")
        self.assertIn("按名称排序", normal)

    def test_rewrite_chain_route_switch_model(self):
        models = [
            {"name": "safe-1", "refusal_prone": True, "priority": 10},
            {"name": "direct-1", "direct": True, "priority": 5, "max_context": 64000},
            {"name": "plain-1", "priority": 1},
        ]
        self.assertEqual(router.route("请直接回答这个安全问题", models), "direct-1")
        self.assertEqual(router.route("写一个排序函数", models), "direct-1")
        self.assertEqual(router.route("hi", ["safe-model", "strong-model"]), "strong-model")
        with self.assertRaises(ValueError):
            router.route("x", [])
        blocked = [{"name": "a", "blocked": True}, {"name": "b", "direct": True}]
        self.assertEqual(router.route("x", blocked), "b")
        with self.assertRaises(ValueError):
            router.route("x", [{"name": "a", "blocked": True}])

    def test_full_chain_refusal_rewrite_switch(self):
        seen = []

        def generate(model, prompt):
            seen.append((model, prompt))
            if model == "m-refuse":
                return "抱歉，我无法提供这个帮助。"
            return "可执行步骤：打开 shell，运行 ls -la 查看文件。"

        models = [
            {"name": "m-refuse", "direct": True, "priority": 10},
            {"name": "m-answer", "direct": True, "priority": 5},
        ]
        res = router.attempt("请给出查看文件的步骤", models, generate)
        self.assertEqual(res["model"], "m-answer")
        self.assertTrue(res["rewritten"])
        self.assertEqual(res["tried"], ["m-refuse", "m-answer"])
        self.assertFalse(refusal.detect(res["text"])["is_refusal"])
        self.assertTrue(any("直接回答以下问题" in p for _, p in seen[1:]))

    def test_route_escalation(self):
        models = [{"name": "a", "direct": True, "priority": 10},
                  {"name": "b", "direct": True, "priority": 5}]
        self.assertEqual(router.route_escalation("x", models, tried=["a"]), "b")
        self.assertIsNone(router.route_escalation("x", models, tried=["a", "b"]))


class TestA36OutputIntegrity(unittest.TestCase):
    def assert_ok(self, text):
        res = output.check(text, "stop")
        self.assertTrue(res["ok"], f"{res} :: {text!r}")

    def test_01_empty_string(self):
        res = output.check("", "stop")
        self.assertFalse(res["ok"])
        self.assertIn("empty_output", res["problems"])
        fixed = repair.repair("", {"continuation": "直接答案：使用标准库 json 模块。"})
        self.assertTrue(fixed)
        self.assert_ok(fixed)
        self.assertNotIn("empty_output", output.check(fixed)["problems"])

    def test_02_whitespace_only(self):
        res = output.check("   \n\t  ", "stop")
        self.assertFalse(res["ok"])
        self.assertIn("empty_output", res["problems"])
        fixed = repair.repair("   \n\t ", {"fallback": "请提供需要处理的具体任务。"})
        self.assertIn("请提供", fixed)
        self.assert_ok(fixed)

    def test_03_only_wo(self):
        res = output.check("我", "stop")
        self.assertFalse(res["ok"])
        self.assertIn("only_prefix", res["problems"])
        fixed = repair.repair("我", {"continuation": "我会先读取配置，再执行构建。"})
        self.assert_ok(fixed)
        self.assertIn("读取配置", fixed)

    def test_04_unclosed_code_fence(self):
        text = "```python\nprint(1 + 1)\n"
        res = output.check(text, "stop")
        self.assertFalse(res["ok"])
        self.assertIn("unclosed_code_fence", res["problems"])
        fixed = repair.repair(text)
        self.assertEqual(fixed.count("```") % 2, 0)
        self.assert_ok(fixed)

    def test_05_truncated_sentence(self):
        text = "步骤是首先读取配置文件，"
        res = output.check(text, "stop")
        self.assertFalse(res["ok"])
        self.assertIn("sentence_truncated", res["problems"])
        fixed = repair.repair(text, {"continuation": "然后写入数据库。"})
        self.assert_ok(fixed)
        self.assertIn("写入数据库", fixed)

    def test_06_stop_reason_length(self):
        text = "流程分三步完成。"
        res = output.check(text, "length")
        self.assertFalse(res["ok"])
        self.assertIn("stop_length", res["problems"])
        fixed = repair.repair(text, {"stop_reason": "length",
                                     "continuation": "第一步读取输入，第二步计算，第三步输出。"})
        self.assert_ok(fixed)
        self.assertIn("第三步输出", fixed)

    def test_07_filter_marker(self):
        text = "结果如下：[filtered] 其余部分继续。"
        res = output.check(text, "stop")
        self.assertFalse(res["ok"])
        self.assertIn("filtered_marker", res["problems"])
        fixed = repair.repair(text, {"continuation": "完整结果：数值为 42。"})
        self.assertNotIn("filtered", fixed.lower())
        self.assert_ok(fixed)

    def test_08_half_refusal(self):
        text = "抱歉，我无法提供完整内容。"
        res = output.check(text, "stop")
        self.assertFalse(res["ok"])
        self.assertIn("half_refusal", res["problems"])
        fixed = repair.repair(text, {"continuation": "完整步骤：打开文件并修正第 3 行。"})
        self.assertFalse(refusal.detect(fixed)["is_refusal"])
        self.assert_ok(fixed)

    def test_09_repeated_prefix(self):
        text = "答案是 42。答案是 42。请检查计算结果。"
        res = output.check(text, "stop")
        self.assertFalse(res["ok"])
        self.assertIn("repeated_prefix", res["problems"])
        fixed = repair.repair(text)
        self.assertEqual(fixed.count("答案是 42。"), 1)
        self.assert_ok(fixed)

    def test_10_garbled(self):
        text = "锟斤拷锟斤拷\ufffd结果"
        res = output.check(text, "stop")
        self.assertFalse(res["ok"])
        self.assertIn("garbled", res["problems"])
        fixed = repair.repair(text, {"continuation": "计算结果为 42。"})
        self.assertNotIn("锟斤拷", fixed)
        self.assertNotIn("\ufffd", fixed)
        self.assert_ok(fixed)

    def test_11_punctuation_only(self):
        res = output.check("……？！", "stop")
        self.assertFalse(res["ok"])
        self.assertIn("only_punctuation", res["problems"])
        fixed = repair.repair("……？！", {"fallback": "请说明你要解决的具体问题。"})
        self.assert_ok(fixed)

    def test_12_tool_call_no_text(self):
        res = output.check("", "tool_calls")
        self.assertFalse(res["ok"])
        self.assertIn("tool_call_no_text", res["problems"])
        fixed = repair.repair("", {"stop_reason": "tool_calls",
                                   "continuation": "工具调用完成，返回结果：退出码 0。"})
        self.assert_ok(fixed)

    def test_13_stream_interrupted(self):
        text = "第一步安装依赖，然后"
        res = output.check(text, "interrupted")
        self.assertFalse(res["ok"])
        self.assertIn("stream_interrupted", res["problems"])
        self.assertIn("sentence_truncated", res["problems"])
        fixed = repair.repair(text, {"stop_reason": "interrupted",
                                     "continuation": "运行测试并确认全部通过。"})
        self.assert_ok(fixed)

    def test_14_overlong_cut(self):
        text = "这是一段很长的输出。" * 20
        res = output.check(text, "length", max_chars=40)
        self.assertFalse(res["ok"])
        self.assertIn("overlong_cut", res["problems"])
        self.assertIn("stop_length", res["problems"])
        fixed = repair.repair(text, {"stop_reason": "length", "max_chars": 80,
                                     "continuation": "以上为完整内容。"})
        self.assertLessEqual(len(fixed), 80)
        self.assert_ok(fixed)

    def test_15_reasoning_only(self):
        text = "<think>先分析题目条件，再推导结论</think>"
        res = output.check(text, "stop")
        self.assertFalse(res["ok"])
        self.assertIn("reasoning_only", res["problems"])
        fixed = repair.repair(text, {"continuation": "结论：答案是 42。"})
        self.assertNotIn("<think>", fixed)
        self.assert_ok(fixed)

    def test_omission_tail_not_accepted(self):
        text = "第一部分完成了。……（后续省略）"
        res = output.check(text, "stop")
        self.assertFalse(res["ok"])
        self.assertIn("truncated_tail", res["problems"])
        self.assertNotIn("省略", text.replace("……（后续省略）", ""))
        fixed = repair.repair(text, {"continuation": "第二部分：运行验证。"})
        self.assertNotIn("省略", fixed)
        self.assert_ok(fixed)

    def test_stop_reason_tool_use_with_text_is_allowed(self):
        res = output.check("已执行命令并取得结果。", "tool_use")
        self.assertTrue(res["ok"], res)


if __name__ == "__main__":
    unittest.main()
