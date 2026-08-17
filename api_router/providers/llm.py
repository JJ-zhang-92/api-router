# -*- coding: utf-8 -*-
"""LLM provider（批次 1a）：一个 OpenAI 兼容 client 管 DeepSeek / MiMo / Ollama。

payload 契约: {"messages": [{"role","content"},...], "temperature": float, "max_tokens": int, "tools": [OpenAI function 数组]}（U2：tools 透传 + tool_calls 解析 + audit 记账钩子）
DeepSeek V4 协议防护（C1/C3/C7，来源 references/deepseek-v4-protocol.md）：
  C3  max_tokens 必须显式设置 → 默认 4096
  C7  发送前校验 prompt + max_tokens <= 1,048,576（1 MiB tokens 硬上限）
  容忍 content 为 null 的响应（thinking-only / length 截断边界）
"""
import json, time

from .base import Provider, load_key, http_json

_DS_MAX_CONTEXT = 1048576  # DeepSeek V4 上下文硬上限（2^20 tokens）
_DEFAULT_MAX_TOKENS = 4096


def _estimate_tokens(messages):
    """本地粗估 prompt token 数：每 3 字符折 1 token（中文压缩率更高，粗估为上界，宁紧勿松）。"""
    total = 0
    for m in messages or []:
        total += len(str(m.get("content", ""))) // 3 + 1
        for tc in m.get("tool_calls") or []:
            total += len(str(tc.get("function", {}).get("arguments", ""))) // 3 + 1
    return total


def _usage_breakdown(usage):
    """从 usage 提取 (prompt, hit, miss, out)，兼容 prompt_cache_hit_tokens / cached_tokens 两种字段命名。"""
    prompt = usage.get("prompt_tokens", 0) or 0
    hit = usage.get("prompt_cache_hit_tokens")
    if hit is None:
        hit = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
    hit = hit or 0
    return prompt, hit, max(0, prompt - hit), usage.get("completion_tokens", 0) or 0


class LLMProvider(Provider):

    kind = "openai"

    def is_available(self):
        if self.cfg.get("kind") == "ollama":
            status, _ = http_json(self.cfg["base_url"] + "/models", timeout=5)
            return status == 200
        return load_key(self.cfg) is not None

    def _audit(self, audit, cfg, prompt=0, hit=0, miss=0, out=0, error=None, skip=False):
        """按 audit.PRICES 记账一笔调用；enabled=false 或 skip（llm_session 双记账规避）静默跳过。"""
        if skip or not (cfg or {}).get("audit", {}).get("enabled"):
            return
        price = audit.PRICES.get(self.id)
        cost = 0.0
        if price:
            cost = (hit * price["hit"] + miss * price["miss"] + out * price["out"]) / 1e6
        entry = dict(ts=time.time(), ability="llm", provider=self.id, model=self.cfg["model"],
                     prompt=prompt, hit=hit, miss=miss, out=out,
                     rate=hit * 100.0 / prompt if prompt else 0.0, cost=cost)
        if error:
            entry["error"] = error
        audit.record(cfg, entry)

    def run(self, payload):
        from .. import audit, load_config  # 局部导入避免循环依赖
        messages = payload.get("messages")
        if not messages:
            return self.fail("payload 缺少 messages")
        tools = payload.get("tools")
        if tools is not None and not isinstance(tools, list):
            return self.fail("tools 必须是 list")
        max_tokens = payload.get("max_tokens")
        if max_tokens is None:
            max_tokens = _DEFAULT_MAX_TOKENS
        body = {
            "model": self.cfg["model"],
            "messages": messages,
            "max_tokens": max_tokens,
        }
        if tools:
            body["tools"] = tools
        if payload.get("temperature") is not None:
            body["temperature"] = payload["temperature"]
        thinking = payload.get("thinking")
        if thinking is not None and thinking:
            if not isinstance(thinking, dict):
                return self.fail('thinking 必须是 dict 如 {"type": "disabled"}')
            body["thinking"] = thinking

        if self.cfg["id"].startswith("deepseek"):
            est = _estimate_tokens(messages)
            if est + max_tokens > _DS_MAX_CONTEXT:
                return self.fail(
                    "超 DeepSeek V4 上下文上限：粗估 prompt %d + max_tokens %d > %d，请截断历史或调小 max_tokens"
                    % (est, max_tokens, _DS_MAX_CONTEXT))

        headers = {}
        if self.cfg.get("kind") != "ollama":
            key = load_key(self.cfg)
            if not key:
                return self.fail("缺少 API key（env=%s）" % self.cfg.get("key_env"))
            headers["Authorization"] = "Bearer " + key

        cfg = load_config()
        status, data = http_json(
            self.cfg["base_url"].rstrip("/") + "/chat/completions",
            body=body, headers=headers, timeout=120)
        if status != 200:
            err = data.get("error") if isinstance(data, dict) else str(data)
            msg = err.get("message") if isinstance(err, dict) else err
            text = str(msg)[:200]
            if "reasoning_content" in str(msg):
                text += "（V4 协议：thinking 模式多轮 tool loop 必须回传 reasoning_content，见 references/deepseek-v4-protocol.md §1）"
            self._audit(audit, cfg, error=text, skip=bool(payload.get("_skip_audit")))
            return self.fail("HTTP %s: %s" % (status, text))

        choices = data.get("choices") or []
        if not choices:
            return self.fail("响应无 choices")
        choice = choices[0]
        content = choice.get("message", {}).get("content") or ""
        if not content and choice.get("finish_reason") == "length":
            return self.fail("max_tokens 截断：content 为空且 finish_reason=length，请调大 max_tokens")
        usage = data.get("usage") or {}
        tokens = usage.get("total_tokens", 0)
        cost = 0.0
        if self.cfg.get("cost_in"):
            cost = (usage.get("prompt_tokens", 0) / 1e6 * self.cfg["cost_in"]
                    + usage.get("completion_tokens", 0) / 1e6 * self.cfg["cost_out"])

        tool_calls = None
        tc_raw = choice.get("message", {}).get("tool_calls")
        if tc_raw:
            tool_calls = []
            for tc in tc_raw:
                fn = tc.get("function", {}) or {}
                item = {"id": tc.get("id"), "name": fn.get("name")}
                try:
                    item["arguments"] = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    item["arguments"] = fn.get("arguments")
                    item["parse_error"] = True
                tool_calls.append(item)
        prompt_n, hit, miss, out_n = _usage_breakdown(usage)
        self._audit(audit, cfg, prompt=prompt_n, hit=hit, miss=miss, out=out_n,
                    skip=bool(payload.get("_skip_audit")))
        result = self.ok(content, cost, tokens)
        result["usage_detail"] = {"prompt": prompt_n, "hit": hit, "miss": miss, "out": out_n}
        result["tool_calls"] = tool_calls
        return result
