"""S3 ctxcore 验收测试：A30 15 场景 + A31 15 场景。"""

from __future__ import annotations

import copy
import hashlib
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from ctxcore.artifacts import ArtifactStore
from ctxcore.budget import estimate_tokens, fits, message_tokens
from ctxcore.codec import encode
from ctxcore.compactor import compact
from ctxcore.models import ModelRegistry
from ctxcore.session import SessionStore, SwitchError
from ctxcore.spans import extract_spans, verify_spans
from ctxcore.switch import SwitchOrchestrator
from ctxcore.verify import verify_switch

REPO_ROOT = Path(__file__).resolve().parent.parent


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class CtxBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.reg = self.make_registry()
        self.session = SessionStore(self.root / "session")

    def tearDown(self):
        self._tmp.cleanup()

    @staticmethod
    def make_registry() -> ModelRegistry:
        reg = ModelRegistry()
        reg.add({
            "name": "big-a", "context_window": 12000, "max_output": 1000,
            "tools": True, "parallel_tools": True, "vision": True, "reasoning": True,
        })
        reg.add({
            "name": "full-c", "context_window": 16000, "max_output": 1000,
            "tools": True, "parallel_tools": False, "vision": True, "reasoning": True,
        })
        reg.add({
            "name": "notools-b", "context_window": 12000, "max_output": 1000,
            "tools": False, "parallel_tools": False, "vision": True, "reasoning": True,
        })
        reg.add({
            "name": "novision-b", "context_window": 12000, "max_output": 1000,
            "tools": True, "parallel_tools": False, "vision": False, "reasoning": True,
        })
        reg.add({
            "name": "small-tiny", "context_window": 900, "max_output": 100,
            "tools": True, "parallel_tools": False, "vision": False, "reasoning": False,
        })
        reg.add({
            "name": "medium-tiny", "context_window": 10000, "max_output": 1000,
            "tools": True, "parallel_tools": False, "vision": True, "reasoning": False,
        })
        return reg

    def seed(self, rounds=3, model="big-a"):
        self.session.append("system", "message", "你是 DSH 助手，必须遵守指令。")
        for i in range(rounds):
            self.session.append("user", "message", f"第{i}轮用户指令")
            self.session.append("assistant", "message", f"第{i}轮助手回答：" + "内容" * 8)
        if model:
            self.session.set_meta(model=model)

    def seed_fillers(self, count=60, text_len=120):
        # 非受保护填充消息，用于触发压缩
        for i in range(count):
            self.session.append("assistant", "message", f"填充{i}:" + "甲" * text_len)

    def spawn_switch(self, to_model, **kw):
        return SwitchOrchestrator(self.session, self.reg, **kw).switch(to_model)


class TestA30(CtxBase):
    # 1. 对话中切
    def test_a30_01_switch_during_conversation(self):
        self.seed(rounds=4)
        before = self.session.events()
        receipt = self.spawn_switch("full-c")
        for key in ("from", "to", "txid", "spans_kept", "spans_externalized",
                    "compacted_ranges", "verified"):
            self.assertIn(key, receipt)
        self.assertEqual(receipt["from"], "big-a")
        self.assertEqual(receipt["to"], "full-c")
        self.assertTrue(receipt["verified"])
        self.assertEqual(receipt["compacted_ranges"], [])
        self.assertEqual(receipt["spans_externalized"], [])
        self.assertGreater(len(receipt["spans_kept"]), 0)
        after = self.session.events()
        self.assertEqual(before, after)
        self.assertEqual(self.session.get_meta()["model"], "full-c")
        self.assertTrue(self.session.verify_chain()["ok"])
        tx = self.session.switches_dir / f"{receipt['txid']}.json"
        self.assertTrue(tx.exists())

    # 2. 工具调用中切
    def test_a30_02_switch_during_tool_call(self):
        self.seed(rounds=1)
        self.session.append(
            "assistant", "tool_call", '{"path":"a.txt","data":"x"}',
            call_id="call-1", name="write_file",
        )
        self.assertEqual(self.session.pending_tool_calls(), ["call-1"])
        receipt = self.spawn_switch("full-c", tool_wait_timeout=0.0)
        self.assertTrue(receipt["verified"])
        self.assertEqual(receipt["tools_marked_unknown"], ["call-1"])
        result = self.session.tool_result_for("call-1")
        self.assertIsNotNone(result)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(self.session.pending_tool_calls(), [])
        # 不重复执行副作用：call-1 只出现一次且在途标记不追加新的 tool_call
        events = self.session.events()
        self.assertEqual(
            sum(1 for e in events if e.get("kind") == "tool_result" and e.get("call_id") == "call-1"), 1
        )
        self.assertEqual(
            sum(1 for e in events if e.get("kind") == "tool_call" and e.get("call_id") == "call-1"), 1
        )
        msgs = encode(self.session.events(), self.reg.get("full-c"))
        call_ids = [tc["id"] for m in msgs for tc in m.get("tool_calls", [])]
        result_ids = [m["tool_call_id"] for m in msgs if m["role"] == "tool"]
        self.assertEqual(call_ids, ["call-1"])
        self.assertEqual(result_ids, ["call-1"])
        # 等待路径：工具在超时前完成终态则不再标 unknown
        self.session.append("assistant", "tool_call", "{}", call_id="call-2", name="read_file")
        t = threading.Thread(target=lambda: (time.sleep(0.05), self.session.append(
            "tool", "tool_result", "ok", call_id="call-2", status="ok")))
        t.start()
        receipt2 = self.spawn_switch("big-a", tool_wait_timeout=0.5)
        t.join()
        self.assertTrue(receipt2["verified"])
        self.assertEqual(receipt2["tools_marked_unknown"], [])
        self.assertEqual(self.session.tool_result_for("call-2")["status"], "ok")

    # 3. 流式输出中切
    def test_a30_03_switch_during_streaming(self):
        self.seed(rounds=1)
        self.session.set_streaming(True)
        self.assertTrue(self.session.is_streaming())
        receipt = self.spawn_switch("full-c")
        self.assertTrue(receipt["verified"])
        self.assertTrue(receipt["stream_aborted"])
        self.assertFalse(self.session.is_streaming())
        aborted = [e for e in self.session.events() if e.get("stream_aborted")]
        self.assertEqual(len(aborted), 1)
        self.assertIn("streaming output aborted and marked", aborted[0]["content"])
        self.assertTrue(self.session.verify_chain()["ok"])
        self.assertEqual(self.session.get_meta()["model"], "full-c")

    # 4. 跨供应商切
    def test_a30_04_cross_provider_switch(self):
        self.session.append("system", "message", "系统提示：稳定输出。")
        self.session.append("user", "message", "请分析这张截图", )
        self.session.append(
            "assistant", "message", "好的，我的推理过程如下",
            reasoning="step-by-step 推理链", images=[{"alt": "界面截图", "handle": "img-01"}],
        )
        self.session.append("assistant", "tool_call", '{"q":1}', call_id="c9", name="search")
        self.session.append("tool", "tool_result", "命中 2 条", call_id="c9", status="ok")
        self.session.set_meta(model="big-a")
        receipt = self.spawn_switch("novision-b")
        self.assertTrue(receipt["verified"])
        self.assertEqual(receipt["from"], "big-a")
        msgs = encode(self.session.events(), self.reg.get("novision-b"))
        # 有 reasoning 能力的模型保留推理字段；切到无 reasoning 模型应剥离
        msgs_reason = encode(self.session.events(), self.reg.get("big-a"))
        self.assertTrue(any(m.get("reasoning") == "step-by-step 推理链" for m in msgs_reason))
        model_no_reasoning = self.reg.get("small-tiny")
        msgs2 = encode(self.session.events(), model_no_reasoning)
        self.assertTrue(all("reasoning" not in m for m in msgs2))
        # 无视觉：不含 image 片段，带 alt+handle
        text_blob = " ".join(
            str(m.get("content")) for m in encode(self.session.events(), self.reg.get("novision-b"))
        )
        self.assertIn("alt: 界面截图", text_blob)
        self.assertIn("img-01", text_blob)
        for m in encode(self.session.events(), self.reg.get("novision-b")):
            self.assertNotIsInstance(m.get("content"), list)
        self.assertEqual(self.session.events()[2]["content"], "好的，我的推理过程如下")

    # 5. 切小窗（压缩）
    def test_a30_05_switch_small_window_compacts(self):
        self.session.append("system", "message", "系统提示：简洁。")
        for i in range(12):
            self.session.append("user", "message", f"问{i}")
        for i in range(60):
            self.session.append("assistant", "message", f"回答{i}" + "甲乙丙丁" * 30)
        self.session.set_meta(model="big-a")
        before = self.session.events()
        receipt = self.spawn_switch("small-tiny")
        self.assertTrue(receipt["verified"])
        self.assertNotEqual(receipt["level"], "L0")
        self.assertTrue(receipt["compacted_ranges"])
        self.assertEqual(receipt["compacted_ranges"], receipt["manifest"]["folded_ranges"])
        self.assertLessEqual(
            receipt["manifest"]["tokens_after"], receipt["manifest"]["budget"]
        )
        self.assertTrue(receipt["manifest"]["fits"])
        # 压缩后用户消息原样保留
        after_compacted, manifest = compact(
            before, receipt["manifest"]["budget"], self.reg.get("small-tiny"),
            artifact_store=ArtifactStore(self.session.root / "artifacts"),
        )
        after_users = {e["seq"]: e for e in after_compacted if e["role"] == "user"}
        before_users = {e["seq"]: e for e in before if e["role"] == "user"}
        self.assertEqual(set(after_users), set(before_users))
        for seq in before_users:
            self.assertEqual(after_users[seq]["hash"], before_users[seq]["hash"])
        self.assertEqual(manifest["folded_ranges"], receipt["compacted_ranges"])
        # 压缩后能装进目标窗口，token 估算一致
        msgs = encode(after_compacted, self.reg.get("small-tiny"))
        self.assertTrue(fits(msgs, self.reg.get("small-tiny")))
        self.assertEqual(message_tokens(msgs), manifest["tokens_after"])
        self.assertGreater(estimate_tokens("甲" * 40), estimate_tokens("x" * 4))
        # 会话本体不被压缩改写
        self.assertEqual(self.session.events(), before)
        self.assertEqual(self.session.get_meta()["model"], "small-tiny")

    # 6. 切无视觉
    def test_a30_06_switch_no_vision(self):
        self.session.append("user", "message", "看这张图：按钮在哪？")
        self.session.append(
            "assistant", "message", "我看到按钮在右下角",
            images=[{"alt": "设置页截图", "handle": "img-7f3a"}],
        )
        self.session.set_meta(model="big-a")
        receipt = self.spawn_switch("novision-b")
        self.assertTrue(receipt["verified"])
        msgs = encode(self.session.events(), self.reg.get("novision-b"))
        for m in msgs:
            self.assertNotIsInstance(m.get("content"), list)
            for part in (m.get("content") if isinstance(m.get("content"), list) else []):
                self.assertNotEqual(part.get("type"), "image")
        assistant_msg = next(m for m in msgs if m["role"] == "assistant")
        self.assertIn("alt: 设置页截图", assistant_msg["content"])
        self.assertIn("handle: img-7f3a", assistant_msg["content"])
        # 有视觉模型保留 image 块
        msgs_vision = encode(self.session.events(), self.reg.get("big-a"))
        vision_parts = [
            p for m in msgs_vision if isinstance(m.get("content"), list)
            for p in m["content"] if p.get("type") == "image"
        ]
        self.assertEqual(len(vision_parts), 1)
        self.assertEqual(vision_parts[0]["handle"], "img-7f3a")

    # 7. 工具 schema 不同
    def test_a30_07_different_tool_schema(self):
        self.reg.add({
            "name": "schema-a", "context_window": 12000, "max_output": 1000,
            "tools": True, "parallel_tools": True, "vision": False, "reasoning": False,
            "tool_schema": ["write_file", "read_file"],
        })
        self.reg.add({
            "name": "schema-b", "context_window": 12000, "max_output": 1000,
            "tools": True, "parallel_tools": False, "vision": False, "reasoning": False,
            "tool_schema": ["read_file"],
        })
        self.session.append("user", "message", "读文件")
        self.session.append("assistant", "tool_call", '{"p":"a"}', call_id="t1", name="read_file")
        self.session.append("tool", "tool_result", "A", call_id="t1", status="ok")
        self.session.append("assistant", "tool_call", '{"p":"b"}', call_id="t2", name="read_file")
        self.session.append("tool", "tool_result", "B", call_id="t2", status="ok")
        self.session.set_meta(model="schema-a")
        receipt = self.spawn_switch("schema-b")
        self.assertTrue(receipt["verified"])
        msgs = encode(self.session.events(), self.reg.get("schema-b"))
        for m in msgs:
            self.assertNotIn("tool_schema", m)
            if m.get("tool_calls"):
                self.assertLessEqual(len(m["tool_calls"]), 1)
        ids = [tc["id"] for m in msgs for tc in m.get("tool_calls", [])]
        self.assertEqual(ids, ["t1", "t2"])
        res_ids = [m["tool_call_id"] for m in msgs if m["role"] == "tool"]
        self.assertEqual(res_ids, ["t1", "t2"])
        msgs_no = encode(self.session.events(), self.reg.get("notools-b"))
        self.assertTrue(all("tool_calls" not in m for m in msgs_no))
        self.assertTrue(all(m["role"] != "tool" for m in msgs_no))

    # 8. 切换失败回滚
    def test_a30_08_switch_failure_rollback(self):
        self.seed(rounds=2)
        before = self.session.events()
        failing = lambda before, after, **kw: {"ok": False, "problems": ["injected mismatch"]}
        orch = SwitchOrchestrator(self.session, self.reg, verifier=failing)
        with self.assertRaises(SwitchError) as cm:
            orch.switch("small-tiny")
        receipt = cm.exception.receipt
        self.assertFalse(receipt["verified"])
        self.assertTrue(receipt["rolled_back"])
        self.assertIn("injected mismatch", " ".join(receipt["problems"]))
        self.assertEqual(self.session.get_meta()["model"], "big-a")
        self.assertEqual(self.session.get_meta().get("switching"), None)
        self.assertEqual(self.session.events(), before)
        self.assertTrue(any(self.session.switches_dir.glob("*.failed.json")))
        # 回滚后可正常切换
        ok_receipt = self.spawn_switch("full-c")
        self.assertTrue(ok_receipt["verified"])
        self.assertEqual(self.session.get_meta()["model"], "full-c")

    # 9. 切换后继续 20 轮
    def test_a30_09_continue_20_rounds_after_switch(self):
        self.seed(rounds=2)
        receipt = self.spawn_switch("full-c")
        self.assertTrue(receipt["verified"])
        base = len(self.session.events())
        for i in range(20):
            self.session.append("user", "message", f"切换后第{i}轮问题：继续分析")
            self.session.append("assistant", "message", f"切换后第{i}轮回答：" + "乙" * 40)
        events = self.session.events()
        self.assertEqual(len(events), base + 40)
        self.assertTrue(self.session.verify_chain()["ok"])
        self.assertEqual(self.session.get_meta()["model"], "full-c")
        user_texts = [e["content"] for e in events if e["role"] == "user"]
        self.assertEqual(len(user_texts), 2 + 20)
        self.assertIn("切换后第19轮问题：继续分析", user_texts)
        msgs = encode(events, self.reg.get("full-c"))
        self.assertEqual(len(msgs), len(events))

    # 10. 切换时记忆/目标并发写
    def test_a30_10_concurrent_write_during_switch(self):
        self.seed(rounds=2)
        appended = []
        errors = []

        def writer():
            try:
                other = SessionStore(self.session.root)
                for i in range(30):
                    appearance = other.append("user", "message", f"并发写入指令 {i}")
                    appended.append(appearance["seq"])
                    other.append("assistant", "message", f"并发目标进度 {i}")
                    time.sleep(0.002)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        t = threading.Thread(target=writer)
        t.start()
        receipt = self.spawn_switch("full-c")
        t.join()
        self.assertEqual(errors, [])
        self.assertTrue(receipt["verified"])
        events = self.session.events()
        self.assertEqual(len(events), 5 + 60)
        self.assertTrue(self.session.verify_chain()["ok"])
        seqs = {e["seq"] for e in events}
        for s in appended:
            self.assertIn(s, seqs)
        self.assertEqual(len(appended), 30)
        texts = [e["content"] for e in events if e["role"] == "user"]
        self.assertEqual(sum(1 for x in texts if x.startswith("并发写入指令")), 30)
        self.assertEqual(self.session.get_meta()["model"], "full-c")

    # 11. 进程被杀后冷启
    def test_a30_11_cold_start_after_process_killed(self):
        root = self.session.root
        script = (
            "import os, sys\n"
            "from ctxcore.session import SessionStore\n"
            f"store = SessionStore({str(root)!r})\n"
            "store.set_meta(model='big-a')\n"
            "store.append('system', 'message', '系统提示：持久化')\n"
            "store.append('user', 'message', '杀掉前写入的用户消息')\n"
            "store.append('assistant', 'message', '杀掉前写入的回答')\n"
            "os._exit(9)\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", script], cwd=str(REPO_ROOT),
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(proc.returncode, 9)
        cold = SessionStore(root)
        events = cold.events()
        self.assertEqual(len(events), 3)
        self.assertTrue(cold.verify_chain()["ok"])
        self.assertEqual(events[1]["content"], "杀掉前写入的用户消息")
        self.assertEqual(cold.get_meta()["model"], "big-a")
        receipt = SwitchOrchestrator(cold, self.reg).switch("full-c")
        self.assertTrue(receipt["verified"])
        self.assertEqual(cold.get_meta()["model"], "full-c")
        self.assertTrue(cold.verify_chain()["ok"])

    # 12. 同会话双端切
    def test_a30_12_same_session_dual_end_switch(self):
        store_a = SessionStore(self.root / "dual")
        store_b = SessionStore(self.root / "dual")
        store_a.append("user", "message", "双端会话")
        store_b.append("assistant", "message", "B 端回答")
        store_a.append("user", "message", "A 端继续")
        self.assertEqual([e["seq"] for e in store_a.events()], [0, 1, 2])
        self.assertTrue(store_a.verify_chain()["ok"])
        store_a.set_meta(model="big-a")
        receipt_a = SwitchOrchestrator(store_a, self.reg).switch("full-c")
        self.assertTrue(receipt_a["verified"])
        receipt_b = SwitchOrchestrator(store_b, self.reg).switch("novision-b")
        self.assertTrue(receipt_b["verified"])
        self.assertEqual(receipt_b["from"], "full-c")
        self.assertEqual(receipt_b["to"], "novision-b")
        self.assertEqual(store_a.get_meta()["model"], "novision-b")
        self.assertTrue(store_a.verify_chain()["ok"])
        self.assertTrue((store_b.switches_dir / f"{receipt_a['txid']}.json").exists())
        self.assertTrue((store_b.switches_dir / f"{receipt_b['txid']}.json").exists())
        self.assertNotEqual(receipt_a["txid"], receipt_b["txid"])

    # 13. 300+ 消息长会话
    def test_a30_13_long_session_300_plus(self):
        self.session.append("system", "message", "系统提示。")
        for i in range(80):
            self.session.append("user", "message", f"问{i}")
            self.session.append("assistant", "message", f"答{i}" + "丙" * 60)
            self.session.append("assistant", "tool_call", '{"i":%d}' % i, call_id=f"c{i}", name="calc")
            self.session.append("tool", "tool_result", f"结果{i}" + "丁" * 70, call_id=f"c{i}", status="ok")
        self.session.set_meta(model="big-a")
        before = self.session.events()
        self.assertEqual(len(before), 321)
        receipt = self.spawn_switch("medium-tiny")
        self.assertTrue(receipt["verified"])
        self.assertNotEqual(receipt["level"], "L0")
        self.assertTrue(receipt["compacted_ranges"])
        self.assertLessEqual(receipt["manifest"]["tokens_after"], receipt["manifest"]["budget"])
        self.assertEqual(len(self.session.events()), 321)
        # 用户消息 seq 与内容全覆盖
        after, manifest = compact(
            before, receipt["manifest"]["budget"], self.reg.get("medium-tiny"),
            artifact_store=ArtifactStore(self.session.root / "artifacts"),
        )
        before_users = {e["seq"]: e["content"] for e in before if e["role"] == "user"}
        after_users = {e["seq"]: e["content"] for e in after if e["role"] == "user"}
        self.assertEqual(before_users, after_users)
        self.assertEqual(len(before_users), 80)
        self.assertEqual(manifest["folded_ranges"], receipt["compacted_ranges"])
        result = verify_switch(before, after, manifest=manifest)
        self.assertTrue(result["ok"], result["problems"])

    # 14. pin 校验
    def test_a30_14_pin_verification(self):
        self.seed(rounds=2)
        pin_event1 = self.session.pin(2)
        pin_event_dup = self.session.pin(2)
        self.assertEqual(pin_event1["seq"], pin_event_dup["seq"])
        self.assertEqual(self.session.pins(), [2])
        self.seed_fillers(count=30, text_len=120)
        self.session.set_meta(model="big-a")
        before = self.session.events()
        receipt = self.spawn_switch("small-tiny")
        self.assertTrue(receipt["verified"])
        self.assertIn(2, [e["seq"] for e in self.session.events()])
        after, manifest = compact(
            before, receipt["manifest"]["budget"], self.reg.get("small-tiny"),
            artifact_store=ArtifactStore(self.session.root / "artifacts"),
        )
        self.assertTrue(verify_switch(before, after, manifest=manifest)["ok"])
        # 被钉扎消息内容不得被压缩覆盖
        pinned_before = next(e for e in before if e["seq"] == 2)
        pinned_after = next(e for e in after if e["seq"] == 2)
        self.assertEqual(pinned_before["hash"], pinned_after["hash"])
        # 篡改被钉扎消息内容 → 校验失败
        tampered = copy.deepcopy(before)
        for e in tampered:
            if e["seq"] == 2:
                e["content"] = "被篡改的回答"
        self.assertFalse(verify_switch(before, tampered)["ok"])
        # 删除 pin 事件 → 校验失败
        no_pin = [copy.deepcopy(e) for e in before if e.get("kind") != "pin"]
        result = verify_switch(before, no_pin)
        self.assertFalse(result["ok"])
        self.assertTrue(any("pin" in p for p in result["problems"]))

    # 15. 切换后导出导入
    def test_a30_15_export_import_after_switch(self):
        self.seed(rounds=2)
        self.session.pin(2)
        receipt = self.spawn_switch("full-c")
        self.assertTrue(receipt["verified"])
        self.session.append("user", "message", "导出前的追加")
        bundle_path = self.root / "export.json"
        info = self.session.export(bundle_path)
        orig_events = self.session.events()
        self.assertEqual(info["count"], len(orig_events))
        new_session = SessionStore(self.root / "imported")
        new_session.import_file(bundle_path)
        self.assertEqual(new_session.events(), orig_events)
        self.assertEqual(new_session.pins(), [2])
        self.assertEqual(new_session.get_meta()["model"], "full-c")
        self.assertTrue(new_session.verify_chain()["ok"])
        receipt2 = SwitchOrchestrator(new_session, self.reg).switch("big-a")
        self.assertTrue(receipt2["verified"])
        self.assertEqual(new_session.get_meta()["model"], "big-a")
        with self.assertRaises(ValueError):
            new_session.import_file(bundle_path)  # 非空会话拒绝导入


class TestA31(CtxBase):
    def make_code_block(self, lines=220):
        body = "\n".join(f"value_{i} = {i} * 7  # 代码行 {i}" for i in range(lines))
        return f"```python\n{body}\n```"

    # 1. 超长代码块切小窗
    def test_a31_01_long_code_block_small_window(self):
        code = self.make_code_block(220)
        self.session.append("system", "message", "系统提示。")
        self.session.append("user", "message", "修复这个脚本")
        self.session.append("assistant", "message", "脚本如下：\n" + code)
        self.session.set_meta(model="big-a")
        store = ArtifactStore(self.session.root / "artifacts")
        receipt = SwitchOrchestrator(self.session, self.reg, artifact_store=store).switch("small-tiny")
        self.assertTrue(receipt["verified"])
        self.assertTrue(receipt["spans_externalized"])
        before = self.session.events()
        spans = extract_spans(before)
        code_span = next(s for s in spans if s["kind"] == "code")
        ext = receipt["manifest"]["spans_externalized"]
        self.assertEqual(len(ext), 1)
        self.assertEqual(ext[0]["sha256"], sha256_text(code_span["text"]))
        self.assertEqual(ext[0]["sha256"], code_span["sha256"])
        self.assertEqual(store.read(ext[0]["artifact_id"]), code_span["text"])
        self.assertNotIn(code_span["span_id"], receipt["spans_kept"])
        self.assertIn(code_span["span_id"], receipt["spans_externalized"])
        # 外置后提示文本带工件清单+读取指路
        after, manifest = compact(
            before, receipt["manifest"]["budget"], self.reg.get("small-tiny"), artifact_store=store
        )
        joined = " ".join(str(e.get("content", "")) for e in after)
        self.assertIn(ext[0]["artifact_id"], joined)
        self.assertIn("ArtifactStore.read", joined)
        self.assertTrue(verify_switch(before, after, manifest=manifest, artifact_store=store)["ok"])

    # 2. 多文件补丁
    def test_a31_02_multi_file_patch(self):
        patch = (
            "--- a/foo.py\n"
            "+++ b/foo.py\n"
            "@@ -1,2 +1,2 @@\n"
            "-x = 1\n"
            "+x = 2\n"
            "--- a/bar.py\n"
            "+++ b/bar.py\n"
            "@@ -1,2 +1,2 @@\n"
            "-y = 1\n"
            "+y = 2\n"
        )
        self.session.append("system", "message", "系统提示。")
        self.session.append("user", "message", "应用这个多文件补丁")
        self.session.append("assistant", "message", "补丁：\n" + patch)
        self.session.set_meta(model="big-a")
        spans = extract_spans(self.session.events())
        diff_spans = [s for s in spans if s["kind"] == "diff"]
        self.assertEqual(len(diff_spans), 2)
        self.assertIn("--- a/foo.py", diff_spans[0]["text"])
        self.assertIn("--- a/bar.py", diff_spans[1]["text"])
        for s in diff_spans:
            self.assertEqual(s["sha256"], sha256_text(s["text"]))
        receipt = self.spawn_switch("medium-tiny")
        self.assertTrue(receipt["verified"])
        before = self.session.events()
        after, manifest = compact(
            before, receipt["manifest"]["budget"], self.reg.get("medium-tiny"),
            artifact_store=ArtifactStore(self.session.root / "artifacts"),
        )
        joined = "\n".join(str(e.get("content", "")) for e in after)
        self.assertIn(patch, joined)
        self.assertTrue(verify_switch(before, after, manifest=manifest)["ok"])

    # 3. 切换中用户追加指令
    def test_a31_03_user_instruction_appended_during_switch(self):
        self.seed(rounds=2)
        extra = {}

        def hook(stage):
            if stage == "after_snapshot":
                ev = self.session.append("user", "message", "补充硬约束：不许修改公开 API")
                extra["seq"] = ev["seq"]

        receipt = self.spawn_switch("full-c", hook=hook)
        self.assertTrue(receipt["verified"])
        events = self.session.events()
        added = next(e for e in events if e["seq"] == extra["seq"])
        self.assertEqual(added["content"], "补充硬约束：不许修改公开 API")
        self.assertEqual(added["role"], "user")
        # 后续压缩也不得折叠该追加指令
        self.seed_fillers(count=40, text_len=120)
        before2 = self.session.events()
        receipt2 = self.spawn_switch("small-tiny")
        self.assertTrue(receipt2["verified"])
        after2, manifest2 = compact(
            before2, receipt2["manifest"]["budget"], self.reg.get("small-tiny"),
            artifact_store=ArtifactStore(self.session.root / "artifacts"),
        )
        found = [e for e in after2 if e["seq"] == extra["seq"]]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["content"], "补充硬约束：不许修改公开 API")
        self.assertTrue(verify_switch(before2, after2, manifest=manifest2)["ok"])

    # 4. 工具输出含代码
    def test_a31_04_tool_output_contains_code(self):
        code = "```python\ndef f():\n    return 42\n```"
        self.session.append("system", "message", "系统提示。")
        self.session.append("user", "message", "读取 foo.py 并说明")
        self.session.append("assistant", "tool_call", '{"path":"foo.py"}', call_id="read-1", name="read_file")
        self.session.append("tool", "tool_result", "文件内容：\n" + code, call_id="read-1", status="ok")
        self.seed_fillers(count=50, text_len=120)
        self.session.set_meta(model="big-a")
        before = self.session.events()
        code_spans = [s for s in extract_spans(before) if s["kind"] == "code"]
        self.assertEqual(len(code_spans), 1)
        receipt = SwitchOrchestrator(self.session, self.reg).switch("small-tiny")
        self.assertTrue(receipt["verified"])
        after, manifest = compact(
            before, receipt["manifest"]["budget"], self.reg.get("small-tiny"),
            artifact_store=ArtifactStore(self.session.root / "artifacts"),
        )
        self.assertIn(code, "\n".join(str(e.get("content", "")) for e in after))
        self.assertEqual(manifest["spans_externalized"], [])
        self.assertTrue(verify_switch(before, after, manifest=manifest)["ok"])
        # 切无 tools 模型：结果成为文本且代码逐字保留
        msgs = encode(after, self.reg.get("notools-b"))
        self.assertTrue(any("return 42" in str(m.get("content")) for m in msgs))
        self.assertTrue(all("tool_calls" not in m for m in msgs))

    # 5. 代码+截图
    def test_a31_05_code_plus_screenshot(self):
        code = "```python\ndef render():\n    return '<button>OK</button>'\n```"
        self.session.append("user", "message", "看图并改代码")
        self.session.append(
            "assistant", "message", "截图里按钮错位，建议代码：\n" + code,
            images=[{"alt": "按钮错位的设置页截图", "handle": "img-shot-9"}],
        )
        self.session.set_meta(model="big-a")
        receipt = self.spawn_switch("novision-b")
        self.assertTrue(receipt["verified"])
        msgs = encode(self.session.events(), self.reg.get("novision-b"))
        ast = next(m for m in msgs if m["role"] == "assistant")
        self.assertIsInstance(ast["content"], str)
        self.assertIn(code, ast["content"])
        self.assertIn("alt: 按钮错位的设置页截图", ast["content"])
        self.assertIn("handle: img-shot-9", ast["content"])
        self.assertNotIn('"type": "image"', str(ast["content"]))
        code_span = next(s for s in extract_spans(self.session.events()) if s["kind"] == "code")
        self.assertEqual(sha256_text(code), code_span["sha256"])

    # 6. 切无工具模型
    def test_a31_06_switch_no_tools_model(self):
        self.session.append("user", "message", "调用工具查一下")
        self.session.append("assistant", "tool_call", '{"q":"dsh"}', call_id="s1", name="search")
        self.session.append("tool", "tool_result", "搜索结果：命中", call_id="s1", status="ok")
        self.session.set_meta(model="big-a")
        receipt = self.spawn_switch("notools-b")
        self.assertTrue(receipt["verified"])
        msgs = encode(self.session.events(), self.reg.get("notools-b"))
        self.assertTrue(all("tool_calls" not in m for m in msgs))
        self.assertTrue(all(m["role"] != "tool" for m in msgs))
        text = "\n".join(str(m.get("content")) for m in msgs)
        self.assertIn("[tool_call search id=s1]", text)
        self.assertIn("[tool_result id=s1 status=ok] 搜索结果：命中", text)
        self.assertTrue(all("tool_calls" not in m and "tool_call_id" not in m for m in msgs))

    # 7. 切无视觉模型
    def test_a31_07_switch_no_vision_model(self):
        self.session.append("user", "message", "对比这两张图")
        self.session.append(
            "assistant", "message", "图一图二差异明显",
            images=[
                {"alt": "图一：登录页", "handle": "img-1"},
                {"alt": "图二：主页", "handle": "img-2"},
            ],
        )
        self.session.append("assistant", "message", "```json\n{\"ok\": true}\n```")
        self.session.set_meta(model="big-a")
        receipt = self.spawn_switch("novision-b")
        self.assertTrue(receipt["verified"])
        msgs = encode(self.session.events(), self.reg.get("novision-b"))
        for m in msgs:
            self.assertNotIsInstance(m.get("content"), list)
        joined = "\n".join(str(m.get("content")) for m in msgs)
        self.assertIn("alt: 图一：登录页", joined)
        self.assertIn("handle: img-2", joined)
        self.assertIn('{"ok": true}', joined)
        spans = extract_spans(self.session.events())
        self.assertTrue(any(s["kind"] == "config" for s in spans))

    # 8. 压缩触发但代码逐字
    def test_a31_08_compaction_but_code_verbatim(self):
        code = "```js\nfunction add(a, b) {\n  return a + b;\n}\n```"
        self.session.append("system", "message", "系统提示：不要改签名。")
        self.session.append("user", "message", "检查函数")
        self.session.append("assistant", "message", "代码如下：\n" + code)
        for i in range(70):
            self.session.append("assistant", "message", f"冗余说明{i}：" + "戊" * 120)
        self.session.set_meta(model="big-a")
        before = self.session.events()
        code_span = next(s for s in extract_spans(before) if s["kind"] == "code")
        self.assertEqual(code_span["text"], code)
        store = ArtifactStore(self.session.root / "artifacts")
        budget = 900
        after, manifest = compact(before, budget, self.reg.get("small-tiny"), artifact_store=store)
        self.assertNotEqual(manifest["level"], "L0")
        self.assertTrue(manifest["folded_ranges"])
        self.assertEqual(manifest["spans_externalized"], [])
        joined = "\n".join(str(e.get("content", "")) for e in after)
        self.assertIn(code, joined)
        self.assertIn(code_span["span_id"], manifest["spans_kept"])
        self.assertTrue(verify_switch(before, after, manifest=manifest)["ok"])
        # 整个切换流程同样保持代码逐字
        receipt = SwitchOrchestrator(self.session, self.reg, artifact_store=store).switch("small-tiny")
        self.assertTrue(receipt["verified"])
        self.assertTrue(receipt["compacted_ranges"])
        self.assertIn(code_span["span_id"], receipt["spans_kept"])

    # 9. 受保护跨度哈希被篡改
    def test_a31_09_protected_span_tampered(self):
        code = "```python\ndef secret():\n    return 'keep-me'\n```"
        self.session.append("user", "message", "记住这段代码")
        self.session.append("assistant", "message", "代码：\n" + code)
        self.session.set_meta(model="big-a")
        before = self.session.events()
        tampered = copy.deepcopy(before)
        tampered[1]["content"] = tampered[1]["content"].replace("keep-me", "changed")
        sv = verify_spans(before, tampered)
        self.assertFalse(sv["ok"])
        self.assertTrue(sv["changed"])
        v = verify_switch(before, tampered)
        self.assertFalse(v["ok"])
        self.assertTrue(any("protected span" in p for p in v["problems"]))
        failing = lambda b, a, **kw: verify_switch(b, tampered)
        orch = SwitchOrchestrator(self.session, self.reg, verifier=failing)
        with self.assertRaises(SwitchError) as cm:
            orch.switch("full-c")
        self.assertFalse(cm.exception.receipt["verified"])
        self.assertTrue(cm.exception.receipt["rolled_back"])
        self.assertEqual(self.session.get_meta()["model"], "big-a")

    # 10. 切换中崩溃冷启
    def test_a31_10_crash_during_switch_cold_start(self):
        self.seed(rounds=2)
        before = self.session.events()

        def crash_hook(stage):
            if stage == "after_snapshot":
                raise SystemExit("simulated process crash")

        orch = SwitchOrchestrator(self.session, self.reg, hook=crash_hook)
        with self.assertRaises(SystemExit):
            orch.switch("full-c")
        # 崩溃时模型未提交，会话事件链完好
        cold = SessionStore(self.session.root)
        self.assertEqual(cold.events(), before)
        self.assertTrue(cold.verify_chain()["ok"])
        self.assertEqual(cold.get_meta()["model"], "big-a")
        committed = [
            p for p in cold.switches_dir.glob("*.json")
            if not p.name.endswith(".snapshot.json") and not p.name.endswith(".failed.json")
        ]
        self.assertEqual(committed, [])
        # 冷启后可正常切换
        receipt = SwitchOrchestrator(cold, self.reg).switch("full-c")
        self.assertTrue(receipt["verified"])
        self.assertEqual(cold.get_meta()["model"], "full-c")
        self.assertIsNone(cold.get_meta().get("switching"))

    # 11. 并发编辑同一文件
    def test_a31_11_concurrent_edit_same_file(self):
        self.session.append("system", "message", "系统提示。")
        errors = []
        locks = [threading.Lock()]

        def editor(tag):
            try:
                store = SessionStore(self.session.root)
                for i in range(5):
                    code = f"```python\n# {tag} edit {i}\nFILE = 'app.py'\nVALUE = {i}\n```"
                    store.append(
                        "assistant", "tool_call", f'{{"path":"app.py","edit":"{tag}{i}"}}',
                        call_id=f"{tag}-{i}", name="edit_file",
                    )
                    store.append("tool", "tool_result", code, call_id=f"{tag}-{i}", status="ok")
            except Exception as exc:  # noqa: BLE001
                with locks[0]:
                    errors.append(exc)

        t1 = threading.Thread(target=editor, args=("A",))
        t2 = threading.Thread(target=editor, args=("B",))
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        self.assertEqual(errors, [])
        events = self.session.events()
        self.assertEqual(len(events), 1 + 20)
        self.assertTrue(self.session.verify_chain()["ok"])
        self.assertEqual(len({e["seq"] for e in events}), 21)
        self.session.set_meta(model="big-a")
        code_spans = [s for s in extract_spans(events) if s["kind"] == "code"]
        self.assertEqual(len(code_spans), 10)
        receipt = SwitchOrchestrator(self.session, self.reg).switch("full-c")
        self.assertTrue(receipt["verified"])
        # 所有 10 处代码跨度均在 kept 中且哈希未变
        for s in code_spans:
            self.assertIn(s["span_id"], receipt["spans_kept"])
        after = self.session.events()
        self.assertEqual(after, events)

    # 12. 代码外置后经工具读回
    def test_a31_12_code_externalized_read_back_via_tool(self):
        code = self.make_code_block(260)
        self.session.append("system", "message", "系统提示。")
        self.session.append("user", "message", "读取大文件")
        self.session.append("assistant", "tool_call", '{"path":"big.py"}', call_id="r1", name="read_file")
        self.session.append("tool", "tool_result", "文件：\n" + code, call_id="r1", status="ok")
        self.session.set_meta(model="big-a")
        store = ArtifactStore(self.session.root / "artifacts")
        receipt = SwitchOrchestrator(self.session, self.reg, artifact_store=store).switch("small-tiny")
        self.assertTrue(receipt["verified"])
        self.assertTrue(receipt["spans_externalized"])
        ext = receipt["manifest"]["spans_externalized"][0]
        original_span = next(
            s for s in extract_spans(self.session.events())
            if s["kind"] == "code" and s["sha256"] == ext["sha256"]
        )
        readback = store.read(ext["artifact_id"])
        self.assertEqual(sha256_text(readback), ext["sha256"])
        self.assertEqual(readback, original_span["text"])
        # 模拟工具读回工件并写入会话
        self.session.append(
            "tool", "tool_result",
            f"readback artifact={ext['artifact_id']} sha256={ext['sha256']}\n{readback}",
            call_id="read-art", status="ok", artifact_id=ext["artifact_id"],
        )
        self.assertTrue(self.session.verify_chain()["ok"])
        self.assertEqual(sha256_text(self.session.events()[-1]["content"].split("\n", 1)[1]), ext["sha256"])
        receipt2 = SwitchOrchestrator(self.session, self.reg, artifact_store=store).switch("full-c")
        self.assertTrue(receipt2["verified"])

    # 13. 指令硬约束不可摘要
    def test_a31_13_hard_constraints_not_summarizable(self):
        system_prompt = (
            "硬约束：1) 禁止修改 /etc 下任何文件；2) 必须保留用户数据；"
            "3) 不得跳过校验；4) 任何失败必须显式报告。"
        )
        self.session.append("system", "message", system_prompt)
        self.session.append("user", "message", "开始执行")
        for i in range(60):
            self.session.append("assistant", "message", f"中间步骤说明{i}：" + "己" * 110)
        self.session.set_meta(model="big-a")
        before = self.session.events()
        store = ArtifactStore(self.session.root / "artifacts")
        after, manifest = compact(before, 800, self.reg.get("small-tiny"), artifact_store=store)
        system_after = after[0]
        self.assertEqual(system_after["seq"], 0)
        self.assertEqual(system_after["content"], system_prompt)
        self.assertEqual(system_after["hash"], before[0]["hash"])
        for rng in manifest["folded_ranges"]:
            self.assertNotIn(0, range(rng[0], rng[1] + 1))
        msgs = encode(after, self.reg.get("small-tiny"))
        self.assertEqual(msgs[0]["role"], "system")
        self.assertEqual(msgs[0]["content"], system_prompt)
        self.assertTrue(verify_switch(before, after, manifest=manifest)["ok"])
        receipt = SwitchOrchestrator(self.session, self.reg, artifact_store=store).switch("small-tiny")
        self.assertTrue(receipt["verified"])
        self.assertIn(system_prompt, [m.get("content") for m in encode(self.session.events(), self.reg.get("small-tiny"))])

    # 14. 切换后导出导入
    def test_a31_14_export_import_after_switch(self):
        code = "```python\nprint('export me')\n```"
        self.session.append("user", "message", "导出测试")
        self.session.append("assistant", "message", "代码：\n" + code)
        self.session.set_meta(model="big-a")
        receipt = self.spawn_switch("novision-b")
        self.assertTrue(receipt["verified"])
        self.session.pin(1)
        bundle = self.root / "bundle.json"
        self.session.export(bundle)
        orig = self.session.events()
        imported = SessionStore(self.root / "imported")
        imported.import_file(bundle)
        self.assertEqual(imported.events(), orig)
        self.assertEqual(imported.pins(), [1])
        self.assertEqual(imported.get_meta()["model"], "novision-b")
        self.assertTrue(verify_spans(orig, imported.events())["ok"])
        receipt2 = SwitchOrchestrator(imported, self.reg).switch("big-a")
        self.assertTrue(receipt2["verified"])
        self.assertEqual(imported.get_meta()["model"], "big-a")

    # 15. 连续切 3 个模型
    def test_a31_15_switch_three_models_in_row(self):
        code = "```python\nclass K:\n    pass\n```"
        self.session.append("system", "message", "系统提示。")
        self.session.append("user", "message", "连续切换测试")
        self.session.append("assistant", "message", "代码：\n" + code)
        self.seed_fillers(count=50, text_len=110)
        self.session.set_meta(model="big-a")
        before = self.session.events()
        targets = ["notools-b", "novision-b", "small-tiny", "full-c"]
        receipts = []
        current = "big-a"
        for target in targets:
            r = SwitchOrchestrator(self.session, self.reg, artifact_store=ArtifactStore(self.session.root / "artifacts")).switch(target)
            self.assertTrue(r["verified"])
            self.assertEqual(r["from"], current)
            self.assertEqual(r["to"], target)
            receipts.append(r)
            current = target
        self.assertEqual(self.session.events(), before)  # 会话事件流不被改写
        self.assertTrue(self.session.verify_chain()["ok"])
        self.assertEqual(self.session.get_meta()["model"], "full-c")
        self.assertEqual(len({r["txid"] for r in receipts}), 4)
        committed = [
            p for p in self.session.switches_dir.glob("*.json")
            if not p.name.endswith(".snapshot.json") and not p.name.endswith(".failed.json")
        ]
        self.assertEqual(len(committed), 4)
        # 每次切换的跨度哈希均未变
        orig_spans = {s["span_id"]: s for s in extract_spans(before)}
        for r in receipts:
            for sid in r["spans_kept"]:
                self.assertIn(sid, orig_spans)
        self.assertIn(
            code,
            " ".join(str(m.get("content")) for m in encode(self.session.events(), self.reg.get("full-c"))),
        )


if __name__ == "__main__":
    unittest.main()
