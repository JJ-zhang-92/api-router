# -*- coding: utf-8 -*-
"""strategy.decide（批次 2）：决策层——router 与 providers 之间的唯一枢纽。

先应用显式本地约束，再处理人工指定、规则、语义路由、本地初判和默认路由。

输出契约: {"channel", "route", "provider_chain", "reason"}
调用方只做机械执行，决策逻辑全部在此。
"""
import json
import urllib.request

from . import embed_router
from .providers.base import is_loopback_url

_OLLAMA_URL = "http://localhost:11434"
_JUDGE_MODEL = "qwen2.5:7b"


_SAFE_ROUTES = ("privacy", "offline")


def _is_local(ability, provider):
    """Only admit known local adapters. A route name alone is not a guarantee."""
    kind = provider["kind"]
    if kind == "ollama":
        model = (provider.get("model") or "").strip().lower()
        return (is_loopback_url(provider.get("base_url", ""))
                and bool(model) and not model.endswith((":cloud", "-cloud")))
    if ability == "llm_session":
        return kind == "session"  # SessionProvider reapplies this policy to its LLM.
    if ability == "image":
        return kind == "script" and provider.get("script") == "genimage_comfy.py"
    return ability == "ocr" and kind == "imgocr"


def _route(ability, ab, channel, route, reason, force=None):
    chain = list(ab["routes"].get(route, []))
    if route in _SAFE_ROUTES:
        providers = {p["id"]: p for p in ab["providers"]}
        chain = [pid for pid in chain if pid in providers and _is_local(ability, providers[pid])]
        if force:
            chain = [force] if force in chain else []
            if not chain:
                reason = f"force={force} 不在 {route} 允许的本地服务中"
        elif not chain:
            reason = f"{ability} 在 {route} 下无可用本地服务，已拒绝外发"
    return {"channel": channel, "route": route, "provider_chain": chain, "reason": reason}


def _rules_match(summary, rules, ability):
    """安全档（privacy/offline）强制优先：数据不出域 > 省钱 > 质量。"""
    for rule in rules:
        if rule.get("route") not in _SAFE_ROUTES:
            continue
        if rule.get("ability", "") not in ("", ability):
            continue
        if any(kw in summary for kw in rule["match"]):
            return rule["route"]
    for rule in rules:
        if rule.get("route") in _SAFE_ROUTES:
            continue
        if rule.get("ability", "") not in ("", ability):
            continue
        if any(kw in summary for kw in rule["match"]):
            return rule["route"]
    return None


def _judge_7b(summary, timeout_s=45):
    """本地 7B 初判：输出 JSON {"route": "quality|cost|privacy|offline"}。失败返回 None。"""
    prompt = (
        "根据任务描述判断应使用哪个模型档位。只输出 JSON，不要任何其他内容：\n"
        '{"route": "quality|cost|privacy|offline"}\n'
        "quality=需要准确/重要/正式交付；cost=简单/批量/草稿；"
        "privacy=涉及个人或敏感数据；offline=要求本地/离线。\n"
        "任务描述：" + summary[:300]
    )
    body = json.dumps({
        "model": _JUDGE_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "format": "json",
        "options": {"temperature": 0},
    }).encode("utf-8")
    req = urllib.request.Request(_OLLAMA_URL + "/api/chat", data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as r:
            data = json.loads(r.read().decode("utf-8"))
        route = json.loads(data.get("message", {}).get("content", "{}")).get("route")
        return route if route in ("quality", "cost", "privacy", "offline") else None
    except Exception:
        return None


def decide(ability, summary, constraints, config):
    """返回 {"channel", "route", "provider_chain", "reason"}。"""
    abilities = config["abilities"]
    ab = abilities.get(ability)
    if ab is None:
        return {"channel": "error", "route": None, "provider_chain": [],
                "reason": "未知能力: %s" % ability}

    constraints = constraints or {}
    force = constraints.get("force")
    # 显式约束先于 legacy、人工指定和分类器。零预算也走本地链。
    local = next((key for key in _SAFE_ROUTES if constraints.get(key)), None)
    if not local and constraints.get("max_cost_cny") == 0:
        local = "offline"
    if local:
        return _route(ability, ab, "manual", local, f"要求本地处理: {local}", force)

    # 0) legacy 模式
    if config.get("mode") == "legacy":
        return {"channel": "legacy", "route": "default",
                "provider_chain": [ab.get("legacy_default", ab["providers"][0]["id"])],
                "reason": "legacy 模式：直连默认主 API"}

    # 1) 无显式本地约束时保留原有的人工指定行为
    if force:
        ids = {p["id"] for p in ab["providers"]}
        if force in ids:
            return {"channel": "manual", "route": "manual",
                    "provider_chain": [force],
                    "reason": "人工指定 force=%s" % force}
        return {"channel": "error", "route": None, "provider_chain": [],
                "reason": "force 指定了不存在的 provider: %s（可用: %s）" % (force, sorted(ids))}

    # 2) 中文规则表
    route = _rules_match(summary, config.get("rules", []), ability)
    if route:
        return _route(ability, ab, "rule", route, "规则命中: %s" % route)

    # 规则检查全文，只给分类器发送截断的摘要。
    summary = summary[:300]
    # 3) embedding 语义路由（毫秒级；中文环境 nomic-embed 不可靠，默认关闭）
    if config.get("embed_router", {}).get("enabled", False):
        route = embed_router.match_intent(summary, config.get("embed_intents", {}))
        if route:
            return _route(ability, ab, "embed", route, "语义路由命中: %s" % route)

    # 4) 本地 7B 初判（~10s，免费；config judge.auto_7b 可关）
    judge = config.get("judge", {})
    if judge.get("auto_7b", True):
        route = _judge_7b(summary, judge.get("timeout_s", 45))
        if route:
            return _route(ability, ab, "llm7b", route, "7B 初判: %s" % route)

    # 5) 默认
    return {"channel": "default", "route": "default",
            "provider_chain": list(ab["routes"].get("default", [])),
            "reason": "默认路由"}
