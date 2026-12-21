# -*- coding: utf-8 -*-
"""SessionProvider（U3）：多轮纪律 loop。

以固定 LLMProvider 为底层模型执行 模型↔工具 循环。纪律引擎逐条代码级强制：
  a. system 冻结   — 起始组装后循环内只 append，无修改路径
  b. 入参校验       — system 必须经 payload.system 传入，messages 禁含 system
  c. provider 固定  — 首轮 decide 一次定 provider，之后复用；HTTP 错仅 failover 一次
  d. append-only   — assistant/tool 消息按序追加，历史绝不回写
  e. 工具执行       — callable 抛异常记文本，连续 2 次熔断；未注册记占位
  f. C7 校验       — 每轮发送前 _estimate_tokens + max_tokens <= 1,048,576
  g. max_steps     — 工具调用轮数上限
  h. 预算断言       — 每轮按 audit.PRICES 累计 cost，超 budget_cny 熔断
  i. 审计           — audit.enabled 时按 llm_session 记账
  j. 停止           — 一轮响应无 tool_calls → 成功返回

payload 契约:
  {"system": str, "messages": [非system消息],
   "tools": {name: callable} | {name: {"fn": callable, "schema": {...}}},
   "max_steps": 6, "budget_cny": 1.0, "max_tokens": int}
返回: {"ok", "data", "steps", "rate", "cost", "history", "decision", "error", "llm_provider"}
"""
import json
import time

from .base import Provider

_DEFAULT_MAX_TOKENS = 4096
_DS_MAX_CONTEXT = 1048576

# 审计价目回退：audit.PRICES 未覆盖的 provider（如 mimo/ollama）用 flash 官方价作保守回退
# （偏贵，保证预算不低估），避免无价目时误记 0 成本。
_FALLBACK_PRICE = {"hit": 0.02, "miss": 1.0, "out": 2.0}


def _to_openai_schema(tools):
    """{name: callable|{fn,schema}} → OpenAI function schema 数组（callable 生成最小 schema）。"""
    out = []
    for name, spec in (tools or {}).items():
        if isinstance(spec, dict):
            schema = spec.get("schema") or {"type": "object", "properties": {}}
            desc = (schema.get("description") if isinstance(schema, dict) else None) or name
        else:
            schema, desc = {"type": "object", "properties": {}}, name
        out.append({"type": "function",
                    "function": {"name": name, "description": desc, "parameters": schema}})
    return out


def _get_fn(spec):
    return spec.get("fn") if isinstance(spec, dict) else spec


def _asst_msg(content, tool_calls):
    msg = {"role": "assistant", "content": content or ""}
    if tool_calls:
        tcs = []
        for tc in tool_calls:
            args = tc.get("arguments")
            args_str = args if isinstance(args, str) else json.dumps(args)
            tcs.append({"id": tc.get("id"), "type": "function",
                        "function": {"name": tc.get("name"), "arguments": args_str}})
        msg["tool_calls"] = tcs
    return msg


class SessionProvider(Provider):

    kind = "session"

    def is_available(self):
        return True

    def _finish(self, ok, data, steps, cost, history, decision, error, rate=0.0,
                llm_provider=None):
        return {"ok": ok, "data": data, "steps": steps, "rate": rate, "cost": cost,
                "history": history, "decision": decision, "error": error,
                "llm_provider": llm_provider,
                "usage": {"cost_cny": cost, "tokens": 0}}

    def run(self, payload, *, local_route=None):
        from .. import load_config, strategy, audit  # 局部导入避免循环依赖
        from . import build_provider
        from .llm import _estimate_tokens

        # b) 入参校验
        system = payload.get("system")
        if not isinstance(system, str):
            return self._finish(False, None, 0, 0.0, [], None, "payload.system 必须为字符串")
        msgs = payload.get("messages")
        if not isinstance(msgs, list):
            return self._finish(False, None, 0, 0.0, [], None, "payload.messages 必须为 list")
        for m in msgs:
            if m.get("role") == "system":
                return self._finish(False, None, 0, 0.0, [], None,
                                    "system 必须经 payload.system 传入，messages 内禁止含 system 消息")

        tools = payload.get("tools") or {}
        max_steps = payload.get("max_steps", 6)
        budget_cny = payload.get("budget_cny", 1.0)
        max_tokens = payload.get("max_tokens", _DEFAULT_MAX_TOKENS)
        thinking = payload.get("thinking")

        # a) system 冻结 + 起始历史（循环内只 append，绝不回写）
        history = [{"role": "system", "content": system}] + list(msgs)

        # c) 首轮决策一次 → provider 固定（复用 llm 路由）
        summary = system + " " + " ".join(str(m.get("content", "")) for m in msgs)
        cfg = load_config()
        # Only inherit the local policy. Outer force refers to the session adapter.
        constraints = {local_route: True} if local_route else None
        decision = strategy.decide("llm", summary, constraints, cfg)
        chain = decision["provider_chain"]
        if not chain:
            return self._finish(False, None, 0, 0.0, history, decision, "llm 路由无可用 provider")
        pool = {p["id"]: build_provider(p) for p in cfg["abilities"]["llm"]["providers"]
                if p["id"] in chain}
        chain_providers = [pool[pid] for pid in chain if pid in pool]
        fixed = next((p for p in chain_providers if p.is_available()), None)
        if fixed is None:
            return self._finish(False, None, 0, 0.0, history, decision, "llm chain 全不可用")
        backup_chain = chain_providers[chain_providers.index(fixed) + 1:]
        failed_over = False

        pid = fixed.id
        model = fixed.cfg.get("model", pid)
        price = audit.PRICES.get(pid) or _FALLBACK_PRICE
        openai_tools = _to_openai_schema(tools)

        total_cost = 0.0
        total_prompt = 0
        total_hit = 0
        total_miss = 0
        total_out = 0
        steps = 0
        tool_fails = 0

        while True:
            # f) C7 校验：每轮发送前
            est = _estimate_tokens(history)
            if est + max_tokens > _DS_MAX_CONTEXT:
                return self._finish(False, None, steps, total_cost, history, decision,
                                    "超上下文上限")

            try:
                res = fixed.run({"messages": history,
                                 "tools": openai_tools or None,
                                 "max_tokens": max_tokens,
                                 "thinking": thinking,
                                 "_skip_audit": True})
            except Exception as e:
                res = {"ok": False, "error": "HTTP %s: %s" % (type(e).__name__, e),
                       "data": None, "tool_calls": None,
                       "usage": {"cost_cny": 0.0, "tokens": 0}}

            # h) 成本：按 audit.PRICES 用真实 hit/miss/out 计（替代粗估全 miss），
            #    无价目 provider 用 flash 官方价保守回退。HTTP 错误轮次不计成本
            #    （无实际 token 消耗）；估算成本为发送前粗估口径，偏保守。
            usage_detail = res.get("usage_detail") or {}
            if res.get("ok") and usage_detail:
                r_prompt = usage_detail.get("prompt", 0)
                r_hit = usage_detail.get("hit", 0)
                r_miss = usage_detail.get("miss", 0)
                r_out = usage_detail.get("out", 0)
                total_prompt += r_prompt
                total_hit += r_hit
                total_miss += r_miss
                total_out += r_out
                cost = (r_hit * price["hit"] + r_miss * price["miss"]
                        + r_out * price["out"]) / 1e6
            else:
                r_prompt = r_hit = r_miss = r_out = 0
                cost = 0.0
            total_cost += cost

            # i) 审计（每轮一行，ability=llm_session；底层 llm 的 _skip_audit 已规避双记账）
            entry = dict(ts=time.time(), ability="llm_session", provider=pid, model=model,
                         prompt=r_prompt, hit=r_hit, miss=r_miss, out=r_out,
                         rate=(r_hit * 100.0 / r_prompt) if r_prompt else 0.0, cost=cost)
            if not res.get("ok"):
                entry["error"] = res.get("error")
            if (cfg.get("audit") or {}).get("enabled"):
                audit.record(cfg, entry)

            if not res.get("ok"):
                err = res.get("error") or ""
                # c) failover 只一次：底层 HTTP 错 → 换 chain 下一个可用，之后仍固定
                if not failed_over and err.startswith("HTTP") and backup_chain:
                    for cand in backup_chain:
                        if cand.is_available():
                            fixed = cand
                            failed_over = True
                            pid = fixed.id
                            model = fixed.cfg.get("model", pid)
                            price = audit.PRICES.get(pid) or _FALLBACK_PRICE
                            break
                    if failed_over:
                        continue  # 重发本轮
                return self._finish(False, None, steps, total_cost, history, decision,
                                    err, llm_provider=pid)

            steps += 1
            content = res.get("data") or ""
            tool_calls = res.get("tool_calls")
            # d) append-only：assistant 消息
            history.append(_asst_msg(content, tool_calls))

            # j) 停止：无 tool_calls → 成功
            if not tool_calls:
                rate = total_hit * 100.0 / total_prompt if total_prompt else 0.0
                return self._finish(True, content, steps, total_cost, history, decision,
                                    None, rate, llm_provider=pid)

            # h) 预算断言（本轮 cost 已累计）
            if total_cost > budget_cny:
                return self._finish(False, None, steps, total_cost, history, decision,
                                    "超预算 %.4f > %.4f" % (total_cost, budget_cny),
                                    llm_provider=pid)

            # g) max_steps：工具调用轮数达上限仍有 tool_calls
            if steps >= max_steps:
                # 历史闭合：末轮 tool_calls 尚未执行 → 为每个补占位 tool 消息
                done = {m.get("tool_call_id") for m in history if m.get("role") == "tool"}
                for tc in (history[-1].get("tool_calls") if history else []) or []:
                    if tc.get("id") not in done:
                        history.append({"role": "tool", "tool_call_id": tc.get("id"),
                                        "content": "达到 max_steps 未执行"})
                return self._finish(False, None, steps, total_cost, history, decision,
                                    "达到 max_steps", llm_provider=pid)

            # e) 工具执行（顺序追加 tool 结果）
            for tc in tool_calls:
                name = tc.get("name")
                spec = tools.get(name)
                args = tc.get("arguments")
                if not isinstance(args, dict):
                    # llm.py 对坏 JSON 保留原始字符串并标 parse_error → 不调用函数
                    history.append({"role": "tool", "tool_call_id": tc.get("id"),
                                    "content": "工具参数解析失败: %s" % str(args)})
                    continue
                fn = _get_fn(spec)
                if fn is None:
                    history.append({"role": "tool", "tool_call_id": tc.get("id"),
                                    "content": "工具未注册: %s" % name})
                    continue
                try:
                    text = str(fn(**args) if args else fn())
                    tool_fails = 0
                except Exception as e:
                    tool_fails += 1
                    text = str(e)
                    if tool_fails >= 2:
                        history.append({"role": "tool", "tool_call_id": tc.get("id"),
                                        "content": text})
                        return self._finish(False, None, steps, total_cost, history,
                                            decision, "工具连续失败 2 次", llm_provider=pid)
                history.append({"role": "tool", "tool_call_id": tc.get("id"),
                                "content": text})
