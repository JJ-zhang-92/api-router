# -*- coding: utf-8 -*-
"""llm_session / llm 2.0 U3 审查修复回归 —— 全 mock 测试（零网络、零烧钱）。

覆盖:
  🔴1 call() 门面透传 steps/rate/cost/history/llm_provider（成功 + 全部失败分支）
  🔴2 usage_detail 透传 + session 真实 rate 累计 + cost 用真实 hit/miss/out
  🟡3 _skip_audit 生效（llm.py 不记账；session 只记 llm_session 行）
  🟡4 无价 provider 用 flash 官方价保守回退
  🟡5 llm_provider 返回实际固定 provider id
  🟡6 arguments parse_error 不调用工具
  🟡7 max_steps history 闭合（占位 tool 消息）

运行: python tests/test_session_mock.py
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))

from api_router import call  # noqa: E402
from api_router import strategy as strategy_mod  # noqa: E402
from api_router import providers as providers_mod  # noqa: E402
from api_router import audit as audit_mod  # noqa: E402
from api_router.providers import SessionProvider, LLMProvider  # noqa: E402
from api_router.providers import llm as llm_mod  # noqa: E402


def make_cfg(audit_log=None):
    """最小可路由配置：llm_session + llm（含一个有价、一个无价的 provider）。"""
    return {
        "mode": "router",
        "audit": {"enabled": bool(audit_log), "log": audit_log or ""},
        "abilities": {
            "llm_session": {
                "legacy_default": "session-default",
                "providers": [{"id": "session-default", "kind": "session", "priority": 1}],
                "routes": {"default": ["session-default"]},
            },
            "llm": {
                "legacy_default": "deepseek-flash",
                "providers": [
                    {"id": "deepseek-flash", "kind": "openai", "model": "deepseek-v4-flash",
                     "key_env": "MOCK_KEY", "cost_in": 0.5, "cost_out": 1.5},
                    {"id": "mimo", "kind": "openai", "model": "mimo-v2.5",
                     "key_env": "MOCK_KEY2", "cost_in": 2.0, "cost_out": 6.0},
                ],
                "routes": {"default": ["deepseek-flash", "mimo"]},
            },
        },
    }


class MockLLM:
    """替代真实 LLMProvider：按脚本返回响应，记录收到的 payload。"""

    def __init__(self, cfg, script):
        self.cfg = cfg
        self.id = cfg["id"]
        self._script = script
        self.calls = []

    def is_available(self):
        return True

    def run(self, payload):
        self.calls.append(payload)
        return self._script(payload)


class SessionEnv:
    """上下文：mock load_config / strategy.decide / build_provider，脚本按 provider 分发。"""

    def __init__(self, scripts=None, llm_chain=("deepseek-flash",), audit_log=None):
        self.cfg = make_cfg(audit_log)
        self.scripts = scripts or {}
        self.llm_chain = list(llm_chain)
        self.providers = {}
        self._patchers = [
            mock.patch("api_router.load_config", return_value=self.cfg),
            mock.patch.object(strategy_mod, "decide", side_effect=self._decide),
            # call() imports the factory directly, while sessions use the module.
            mock.patch("api_router.build_provider", side_effect=self._build),
            mock.patch.object(providers_mod, "build_provider", side_effect=self._build),
        ]

    def _decide(self, ability, summary, constraints=None, config=None):
        if ability == "llm":
            return {"channel": "manual", "route": None, "reason": "mock",
                    "provider_chain": self.llm_chain}
        return {"channel": "rule", "route": "default", "reason": "mock",
                "provider_chain": ["session-default"]}

    def _build(self, p):
        if p["id"] == "session-default":
            return SessionProvider(p)
        pv = MockLLM(p, self.scripts.get(p["id"]))
        self.providers[p["id"]] = pv
        return pv

    def __enter__(self):
        for p in self._patchers:
            p.start()
        return self

    def __exit__(self, *a):
        for p in self._patchers:
            p.stop()


def _simple_result(prompt=1000, hit=0, miss=1000, out=100, data="ok", tool_calls=None):
    return {"ok": True, "data": data, "tool_calls": tool_calls,
            "usage": {"tokens": prompt + out},
            "usage_detail": {"prompt": prompt, "hit": hit, "miss": miss, "out": out}}


class TestLLMUsageDetailAndSkipAudit(unittest.TestCase):

    def _provider(self):
        return LLMProvider({"id": "deepseek-flash", "kind": "openai",
                            "base_url": "https://api.deepseek.com/v1",
                            "model": "deepseek-v4-flash", "key_env": "MOCK_KEY",
                            "cost_in": 0.5, "cost_out": 1.5})

    def _cfg(self):
        cfg = make_cfg()
        cfg["audit"]["enabled"] = True
        return cfg

    def test_usage_detail_and_skip_audit(self):
        p = self._provider()
        os.environ["MOCK_KEY"] = "sk-test"
        try:
            resp = (200, {"choices": [{"message": {"content": "hi", "tool_calls": None}}],
                          "usage": {"prompt_tokens": 100, "completion_tokens": 10,
                                    "prompt_cache_hit_tokens": 30}})
            with mock.patch.object(llm_mod, "http_json", return_value=resp), \
                 mock.patch("api_router.load_config", return_value=self._cfg()), \
                 mock.patch.object(audit_mod, "record") as rec:
                r = p.run({"messages": [{"role": "user", "content": "hi"}], "_skip_audit": True})
                self.assertTrue(r["ok"])
                self.assertEqual(r["usage_detail"], {"prompt": 100, "hit": 30, "miss": 70, "out": 10})
                rec.assert_not_called()

                r2 = p.run({"messages": [{"role": "user", "content": "hi"}]})
                self.assertTrue(r2["ok"])
                self.assertEqual(r2["usage_detail"], {"prompt": 100, "hit": 30, "miss": 70, "out": 10})
                self.assertEqual(rec.call_count, 1)
                entry = rec.call_args[0][1]
                self.assertEqual(entry["ability"], "llm")
                self.assertEqual((entry["prompt"], entry["hit"], entry["miss"], entry["out"]),
                                 (100, 30, 70, 10))
        finally:
            os.environ.pop("MOCK_KEY", None)

    def test_cached_tokens_variant(self):
        p = self._provider()
        os.environ["MOCK_KEY"] = "sk-test"
        try:
            resp = (200, {"choices": [{"message": {"content": "hi", "tool_calls": None}}],
                          "usage": {"prompt_tokens": 100, "completion_tokens": 10,
                                    "prompt_tokens_details": {"cached_tokens": 40}}})
            with mock.patch.object(llm_mod, "http_json", return_value=resp), \
                 mock.patch("api_router.load_config", return_value=self._cfg()), \
                 mock.patch.object(audit_mod, "record"):
                r = p.run({"messages": [{"role": "user", "content": "hi"}]})
                self.assertEqual(r["usage_detail"], {"prompt": 100, "hit": 40, "miss": 60, "out": 10})
        finally:
            os.environ.pop("MOCK_KEY", None)

    def test_skip_audit_does_not_affect_request(self):
        """_skip_audit 只影响记账，body 不含该字段。"""
        p = self._provider()
        os.environ["MOCK_KEY"] = "sk-test"
        sent = {}

        def fake_http(url, body=None, headers=None, timeout=60, method=None):
            sent["body"] = body
            return (200, {"choices": [{"message": {"content": "hi", "tool_calls": None}}],
                          "usage": {"prompt_tokens": 100, "completion_tokens": 10}})

        try:
            with mock.patch.object(llm_mod, "http_json", side_effect=fake_http), \
                 mock.patch("api_router.load_config", return_value=self._cfg()), \
                 mock.patch.object(audit_mod, "record"):
                r = p.run({"messages": [{"role": "user", "content": "hi"}], "_skip_audit": True})
                self.assertTrue(r["ok"])
                self.assertNotIn("_skip_audit", sent["body"])
        finally:
            os.environ.pop("MOCK_KEY", None)


class TestSession(unittest.TestCase):

    def _payload(self, **kw):
        base = {"system": "你是助手",
                "messages": [{"role": "user", "content": "你好"}],
                "budget_cny": 100.0}
        base.update(kw)
        return base

    def test_call_passthrough_and_real_cost(self):
        env = SessionEnv(scripts={"deepseek-flash": lambda p: _simple_result()})
        with env:
            r = call("llm_session", self._payload())
        self.assertTrue(r["ok"])
        for k in ("steps", "rate", "cost", "history", "llm_provider"):
            self.assertIn(k, r, k)
        self.assertEqual(r["steps"], 1)
        self.assertEqual(r["rate"], 0.0)
        self.assertAlmostEqual(r["cost"], (1000 * 1.0 + 100 * 2.0) / 1e6, places=9)
        self.assertEqual(r["llm_provider"], "deepseek-flash")
        self.assertEqual([m["role"] for m in r["history"]], ["system", "user", "assistant"])

    def test_real_rate_accumulation(self):
        state = {"n": 0}

        def script(payload):
            state["n"] += 1
            if state["n"] == 1:
                return _simple_result(prompt=1000, hit=500, miss=500, out=50, data="",
                                      tool_calls=[{"id": "c1", "name": "add",
                                                   "arguments": {"a": 1, "b": 2}}])
            return _simple_result(prompt=1000, hit=0, miss=1000, out=100, data="done")

        env = SessionEnv(scripts={"deepseek-flash": script})
        with env:
            r = call("llm_session", self._payload(tools={"add": lambda a, b: a + b}))
        self.assertTrue(r["ok"])
        self.assertEqual(r["steps"], 2)
        self.assertEqual(r["rate"], 25.0)  # (500+0)/(1000+1000)
        expected = (500 * 0.02 + 500 * 1.0 + 50 * 2.0
                    + 0 * 0.02 + 1000 * 1.0 + 100 * 2.0) / 1e6
        self.assertAlmostEqual(r["cost"], expected, places=9)
        tool_contents = [m["content"] for m in r["history"] if m.get("role") == "tool"]
        self.assertEqual(tool_contents, ["3"])

    def test_skip_audit_double_bookkeeping(self):
        fd, log_path = tempfile.mkstemp(suffix=".jsonl")
        os.close(fd)
        try:
            state = {"n": 0}

            def script(payload):
                state["n"] += 1
                self.assertIs(payload.get("_skip_audit"), True)
                if state["n"] == 1:
                    return _simple_result(prompt=1000, miss=1000, out=50, data="",
                                          tool_calls=[{"id": "c1", "name": "add",
                                                       "arguments": {"a": 1, "b": 2}}])
                return _simple_result(prompt=1000, miss=1000, out=100, data="done")

            env = SessionEnv(scripts={"deepseek-flash": script}, audit_log=log_path)
            with env:
                r = call("llm_session", self._payload(tools={"add": lambda a, b: a + b}))
            self.assertTrue(r["ok"])
            with open(log_path, encoding="utf-8") as f:
                lines = [json.loads(l) for l in f if l.strip()]
            self.assertEqual(len(lines), 2)  # 每轮 1 行
            for entry in lines:
                self.assertEqual(entry["ability"], "llm_session")  # 无 llm 行 → 无双记账
        finally:
            os.unlink(log_path)

    def test_parse_error_does_not_call_tool(self):
        state = {"n": 0, "called": 0}

        def add(*a, **k):
            state["called"] += 1
            return 99

        def script(payload):
            state["n"] += 1
            if state["n"] == 1:
                return _simple_result(prompt=100, miss=100, out=10, data="",
                                      tool_calls=[{"id": "c1", "name": "add",
                                                   "arguments": '{"a": 1,',
                                                   "parse_error": True}])
            return _simple_result(prompt=100, miss=100, out=10, data="done")

        env = SessionEnv(scripts={"deepseek-flash": script})
        with env:
            r = call("llm_session", self._payload(tools={"add": add}))
        self.assertTrue(r["ok"])
        self.assertEqual(state["called"], 0)
        fails = [m["content"] for m in r["history"] if "工具参数解析失败" in str(m.get("content", ""))]
        self.assertEqual(len(fails), 1)
        self.assertIn('{"a": 1,', fails[0])

    def test_max_steps_history_closed(self):
        state = {"called": 0}

        def add(*a, **k):
            state["called"] += 1
            return 99

        def script(payload):
            return _simple_result(prompt=100, miss=100, out=10, data="",
                                  tool_calls=[
                                      {"id": "c1", "name": "add", "arguments": {"a": 1, "b": 2}},
                                      {"id": "c2", "name": "add", "arguments": {"a": 3, "b": 4}}])

        env = SessionEnv(scripts={"deepseek-flash": script})
        with env:
            # 直调 SessionProvider（call() 在失败时抹平内层 error/history，无法验证闭合）
            sp = SessionProvider({"id": "session-default", "kind": "session"})
            r = sp.run(self._payload(tools={"add": add}, max_steps=1))
        self.assertFalse(r["ok"])
        self.assertIn("达到 max_steps", r["error"])
        self.assertEqual(state["called"], 0)  # 熔断时工具未执行
        self.assertEqual([m["role"] for m in r["history"]][-3:], ["assistant", "tool", "tool"])
        tail = [m["content"] for m in r["history"] if m.get("role") == "tool"]
        self.assertEqual(tail, ["达到 max_steps 未执行", "达到 max_steps 未执行"])

    def test_fallback_price_for_uncovered_provider(self):
        env = SessionEnv(scripts={"mimo": lambda p: _simple_result()}, llm_chain=("mimo",))
        with env:
            r = call("llm_session", self._payload())
        self.assertTrue(r["ok"])
        self.assertEqual(r["llm_provider"], "mimo")
        # mimo 无价目 → flash 官方价保守回退
        self.assertAlmostEqual(r["cost"], (1000 * 1.0 + 100 * 2.0) / 1e6, places=9)

    def test_all_providers_failed_passthrough(self):
        def failing(payload):
            return {"ok": False, "error": "mock 失败", "data": None, "tool_calls": None,
                    "usage": {"cost_cny": 0.0, "tokens": 0}}

        env = SessionEnv(scripts={"deepseek-flash": failing}, llm_chain=("deepseek-flash",))
        with env:
            r = call("llm", {"messages": [{"role": "user", "content": "hi"}]})
        self.assertFalse(r["ok"])
        self.assertIn("全部 provider 失败", r["error"])
        for k in ("steps", "rate", "cost", "history", "llm_provider"):
            self.assertIsNone(r[k], k)


if __name__ == "__main__":
    unittest.main(verbosity=2)
