# -*- coding: utf-8 -*-
"""embed_router（批次 1e）：nomic-embed 本地向量语义路由（借鉴 semantic-router 思路）。

match_intent(text) -> route 名 | None。调本机 Ollama nomic-embed-text（毫秒级），
失败（Ollama 未启动/模型缺失）返回 None，由上层降级到 7B 初判。
"""
import json
import math
import os
import urllib.request

_OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
_MODEL = "nomic-embed-text"
_THRESHOLD = 0.62
_ANCHOR_CACHE = {}


def _embed(text):
    body = json.dumps({"model": _MODEL, "prompt": text}).encode("utf-8")
    req = urllib.request.Request(_OLLAMA_URL + "/api/embeddings", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read().decode("utf-8"))
    return data.get("embedding")


def _cosine(a, b):
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    return dot / (na * nb) if na and nb else 0.0


def match_intent(text, intents):
    """intents: {"quality": [...], "cost": [...], ...}。返回 route 名或 None。"""
    if not text or not intents:
        return None
    try:
        q = _embed(text[:500])
    except Exception:
        return None
    best_route, best_score = None, 0.0
    for route, anchors in intents.items():
        for anchor in anchors:
            key = (route, anchor)
            if key not in _ANCHOR_CACHE:
                try:
                    _ANCHOR_CACHE[key] = _embed(anchor)
                except Exception:
                    _ANCHOR_CACHE[key] = None
            a = _ANCHOR_CACHE[key]
            if a is None:
                continue
            score = _cosine(q, a)
            if score > best_score:
                best_route, best_score = route, score
    return best_route if best_score >= _THRESHOLD else None
