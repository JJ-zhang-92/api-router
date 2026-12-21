"""入口级测试，使用仓库配置和模拟服务商，仅使用本机回环网络。"""
import copy
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
import unittest
from unittest.mock import patch

import api_router
from api_router.providers.base import http_json


class LocalTransportTest(unittest.TestCase):
    def test_loopback_bypasses_proxy_and_refuses_redirect(self):
        paths = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                paths.append(self.path)
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/unexpected")
                else:
                    self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}"
                with patch.dict(os.environ, http_proxy="http://127.0.0.1:1", no_proxy=""):
                    self.assertEqual(http_json(url + "/models", timeout=3)[0], 200)
                    self.assertEqual(http_json(url + "/redirect", timeout=3)[0], 302)
                self.assertEqual(paths, ["/models", "/redirect"])
            finally:
                server.shutdown()
                thread.join()


class LocalRoutingTest(unittest.TestCase):
    def setUp(self):
        self.cfg = copy.deepcopy(api_router.load_config())
        self.cfg["audit"] = {"enabled": False}
        self.cfg["judge"]["auto_7b"] = True
        self.cfg["embed_router"]["enabled"] = False
        self.llm = self.cfg["abilities"]["llm"]
        self.local = self.llm["routes"]["offline"][0]
        self.cloud = self.llm["routes"]["default"][0]
        self.calls = []

        def mock(target, *args, **kwargs):
            p = patch(target, *args, **kwargs)
            self.addCleanup(p.stop)
            return p.start()

        mock("api_router.load_config", return_value=self.cfg)
        self.judge = mock("api_router.strategy._judge_7b", return_value=None)
        self.embed = mock("api_router.strategy.embed_router.match_intent", return_value=None)
        mock("urllib.request.urlopen", side_effect=AssertionError("unexpected network"))
        self.probe = mock("api_router.providers.llm.LLMProvider.is_available",
                          autospec=True, side_effect=self.available)
        self.send = mock("api_router.providers.llm.LLMProvider.run", autospec=True,
                         return_value={"ok": True, "data": "mock response"})

    def available(self, provider):
        self.calls.append(provider.id)
        return True

    def invoke(self, constraints, text="你好", session=False):
        data = {"messages": [{"role": "user", "content": text}]}
        if session:
            data["system"] = "test"
        return api_router.call("llm_session" if session else "llm", data, constraints)

    def test_explicit_local_routes_bypass_classifiers(self):
        self.cfg["embed_router"]["enabled"] = True
        for flag in ("privacy", "offline"):
            with self.subTest(flag=flag):
                result = self.invoke({flag: True})
                self.assertEqual(result["provider_used"], self.local)
                self.assertEqual(result["decision"]["route"], flag)
        self.judge.assert_not_called()
        self.embed.assert_not_called()

    def test_zero_budget_never_chooses_paid_default(self):
        self.assertEqual(self.invoke({"max_cost_cny": 0})["provider_used"], self.local)

    def test_legacy_does_not_bypass_local_requirement(self):
        self.cfg["mode"] = "legacy"
        self.assertEqual(self.invoke({"offline": True})["provider_used"], self.local)

    def test_conflicting_force_rejected_before_any_provider_probe(self):
        result = self.invoke({"force": self.cloud, "privacy": True})
        self.assertFalse(result["ok"])
        self.assertIn("force", result["error"])
        self.probe.assert_not_called()
        self.send.assert_not_called()

    def test_allowed_force_and_default_unchanged(self):
        self.assertEqual(self.invoke({"force": self.local, "offline": True})["provider_used"], self.local)
        self.assertEqual(self.invoke({"force": self.cloud})["provider_used"], self.cloud)
        self.assertEqual(self.invoke({})["provider_used"], self.cloud)

    def test_empty_local_chain_fails_closed(self):
        self.llm["routes"].pop("privacy")
        self.assertFalse(self.invoke({"privacy": True})["ok"])
        self.probe.assert_not_called()

    def test_unavailable_local_never_probes_remote_backup(self):
        self.llm["routes"]["offline"] = [self.cloud, self.local, self.cloud]
        self.probe.side_effect = lambda provider: self.calls.append(provider.id) or False
        self.assertFalse(self.invoke({"offline": True})["ok"])
        self.assertEqual(self.calls, [self.local])
        self.send.assert_not_called()

    def test_external_ollama_not_local_even_if_listed(self):
        local = next(p for p in self.llm["providers"] if p["id"] == self.local)
        local["base_url"] = "https://remote.example.org/v1"
        self.assertFalse(self.invoke({"privacy": True}, "客户资料")["ok"])
        self.probe.assert_not_called()

    def test_local_rule_after_long_prefix(self):
        self.assertEqual(self.invoke({}, "甲" * 350 + "不上传")["provider_used"], self.local)

    def test_cloud_model_on_local_gateway_is_rejected(self):
        local = next(p for p in self.llm["providers"] if p["id"] == self.local)
        local["model"] = "example:cloud"
        self.assertFalse(self.invoke({"offline": True})["ok"])
        self.probe.assert_not_called()

    def test_local_fallback_succeeds_without_contacting_cloud(self):
        local = next(p for p in self.llm["providers"] if p["id"] == self.local)
        self.llm["providers"].append(dict(local, id="local-backup"))
        self.llm["routes"]["offline"] = [self.local, self.cloud, "local-backup"]
        self.send.side_effect = [{"ok": False, "error": "HTTP 500"}, {"ok": True, "data": "ok"}]
        result = self.invoke({"offline": True})
        self.assertEqual(result["provider_used"], "local-backup")
        self.assertEqual(self.calls, [self.local, "local-backup"])

    def test_explicit_offline_for_session_across_rounds(self):
        self.send.side_effect = [
            {"ok": True, "data": "", "tool_calls": [{"id": "1", "name": "unknown", "arguments": {}}]},
            {"ok": True, "data": "second round"},
        ]
        result = self.invoke({"offline": True, "force": "session-default"}, session=True)
        self.assertEqual(result["steps"], 2)
        self.assertEqual([c.args[0].id for c in self.send.call_args_list], [self.local, self.local])
        self.judge.assert_not_called()

    def test_no_local_vision_provider(self):
        self.assertFalse(api_router.call("vision", {"question": "hi"}, {"offline": True})["ok"])
        self.probe.assert_not_called()

    def test_session_preserves_outer_policy(self):
        self.judge.side_effect = ["privacy", "quality"]
        result = self.invoke({}, session=True)
        self.assertEqual(result["llm_provider"], self.local)
        self.assertEqual(self.judge.call_count, 1)

    def test_session_http_error_never_retries_in_cloud(self):
        self.llm["routes"]["privacy"] = [self.local, self.cloud]
        self.send.return_value = {"ok": False, "error": "HTTP 500"}
        result = self.invoke({"privacy": True}, session=True)
        self.assertFalse(result["ok"])
        self.assertEqual(self.calls, [self.local])
        self.assertEqual(self.send.call_count, 1)

    def test_rule_and_model_routes_also_filter_cloud(self):
        self.llm["routes"]["privacy"] = [self.cloud, self.local]
        self.judge.return_value = "privacy"
        for text in ("客户合同", "你好"):
            self.assertEqual(self.invoke({}, text)["provider_used"], self.local)


if __name__ == "__main__":
    unittest.main()
