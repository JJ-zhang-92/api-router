# -*- coding: utf-8 -*-
"""api_router — 统一 API 切换机制（连接点 A：唯一对外入口）。

用法:
    import api_router
    result = api_router.call("llm", {"messages": [...]}, constraints={"force": "deepseek-flash"})
    result = api_router.call("search", {"query": "...", "max_results": 5})
    result = api_router.call("image", {"prompt": "...", "out": "C:/tmp/x.png", "size": "1024x1024"})

    返回:
    {"ok", "data", "provider_used", "fallback_chain", "decision": {"channel","route","reason"},
     "tool_calls", "audit", "steps", "rate", "cost", "history", "llm_provider"}
     # tool_calls/audit/steps/rate/cost/history/llm_provider: provider 透传扩展字段，缺失时为 None

能力: llm / vision / image / search / ocr
constraints: privacy / offline / max_cost_cny=0 优先于 force=provider_id
"""
import json
import os
from . import strategy
from .providers import build_provider, SessionProvider

_HERE = os.path.dirname(os.path.abspath(__file__))
_CONFIG_PATH = os.path.join(_HERE, "config.json")

_config = None


def load_config():
    global _config
    if _config is None:
        with open(_CONFIG_PATH, encoding="utf-8") as f:
            _config = json.load(f)
    return _config


def reload_config():
    global _config
    _config = None
    return load_config()


def _summarize(ability, payload):
    if ability == "llm":
        msgs = payload.get("messages") or []
        return " ".join(str(m.get("content", "")) for m in msgs)
    if ability == "llm_session":
        sys_s = payload.get("system") or ""
        msgs = payload.get("messages") or []
        return str(sys_s) + " " + " ".join(str(m.get("content", "")) for m in msgs)
    if ability == "vision":
        return str(payload.get("question", ""))
    if ability == "image":
        return str(payload.get("prompt", ""))
    if ability == "search":
        return str(payload.get("query", ""))
    if ability == "ocr":
        return str(payload.get("image_path", "")) + " " + str(payload.get("qa", ""))
    return str(payload)[:300]


def call(ability, payload, constraints=None):
    config = load_config()
    ab = config["abilities"].get(ability)
    if ab is None:
        return {"ok": False, "data": None, "provider_used": None,
                "fallback_chain": [], "error": "未知能力: %s" % ability,
                "decision": {"channel": "error", "route": None, "reason": "未知能力"},
                "tool_calls": None, "audit": None,
                "steps": None, "rate": None, "cost": None,
                "history": None, "llm_provider": None}

    decision = strategy.decide(ability, _summarize(ability, payload),
                               constraints, config)
    chain = decision["provider_chain"]
    if not chain:
        return {"ok": False, "data": None, "provider_used": None,
                "fallback_chain": [], "error": "该路由无可用 provider: " + decision["reason"],
                "decision": decision, "tool_calls": None, "audit": None,
                "steps": None, "rate": None, "cost": None,
                "history": None, "llm_provider": None}

    providers = {p["id"]: build_provider(p) for p in ab["providers"] if p["id"] in chain}
    attempted = []
    last_result = None
    for pid in chain:
        p = providers.get(pid)
        if p is None:
            attempted.append(pid + "(未注册)")
            continue
        if not p.is_available():
            attempted.append(pid + "(不可用)")
            continue
        attempted.append(pid)
        if isinstance(p, SessionProvider) and decision["route"] in strategy._SAFE_ROUTES:
            result = p.run(payload, local_route=decision["route"])
        else:
            result = p.run(payload)
        if result.get("ok"):
            return {"ok": True, "data": result["data"],
                    "provider_used": pid,
                    "fallback_chain": attempted,
                    "error": None, "decision": decision,
                    "tool_calls": result.get("tool_calls"),
                    "audit": result.get("audit"),
                    "steps": result.get("steps"), "rate": result.get("rate"),
                    "cost": result.get("cost"), "history": result.get("history"),
                    "llm_provider": result.get("llm_provider"),
                    "usage_detail": result.get("usage_detail")}
        # 主 API 失败 → 记录本次失败结果，继续下一个（fallback）
        last_result = result

    error = "全部 provider 失败" + (": " + str(last_result.get("error"))
             if last_result and last_result.get("error") else "")
    return {"ok": False, "data": None, "provider_used": None,
            "fallback_chain": attempted, "error": error,
            "decision": decision, "tool_calls": None, "audit": None,
            "steps": last_result.get("steps") if last_result else None,
            "rate": last_result.get("rate") if last_result else None,
            "cost": last_result.get("cost") if last_result else None,
            "history": last_result.get("history") if last_result else None,
            "llm_provider": last_result.get("llm_provider") if last_result else None}


# CLI: python -m api_router <ability> <json-payload> [--force id]
def _cli():
    import sys
    # Windows stdout defaults to the ANSI code page (GBK) and crashes on
    # characters outside it (e.g. U+2713 ✓ in LLM output). Force UTF-8 so the
    # parent process receives the exact bytes regardless of console code page.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if len(sys.argv) < 3:
        print("用法: python -m api_router <ability> <payload.json> [--force <id>]")
        print("  python -m api_router llm '{\"messages\": [{\"role\":\"user\",\"content\":\"你好\"}]}'")
        sys.exit(1)
    ability = sys.argv[1]
    payload = json.loads(sys.argv[2])
    constraints = None
    if "--force" in sys.argv:
        constraints = {"force": sys.argv[sys.argv.index("--force") + 1]}
    result = call(ability, payload, constraints)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _cli()
