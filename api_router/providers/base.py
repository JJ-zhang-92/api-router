# -*- coding: utf-8 -*-
"""Provider 抽象协议（api_router 连接点 C）。

所有 provider 必须实现 is_available() 与 run(payload)，
返回统一结构 {"ok": bool, "data": ..., "error": str|None, "usage": {"cost_cny": float, "tokens": int}}。
"""
import json
import os
import re
import sys
import urllib.request
import urllib.error
from urllib.parse import urlsplit


def is_loopback_url(url):
    try:
        parts = urlsplit(url)
        return (parts.scheme in ("http", "https") and parts.username is None
                and parts.hostname in ("localhost", "127.0.0.1", "::1"))
    except (ValueError, TypeError):
        return False


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _load_key_from_yaml(path, key_path):
    """YAML 单层 key: value 解析（.credentials.yaml 风格：`DEEPSEEK_API_KEY: sk-xxx`）。
    key_path 形如 'DEEPSEEK_API_KEY'。失败返回 None。"""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
        # 兼容 'key: value'、'key: "value"'、'key=value'
        pat = re.compile(r'^\s*%s\s*[:=]\s*["\']?([^"\'\s#]+)' % re.escape(key_path), re.M)
        m = pat.search(text)
        return m.group(1) if m else None
    except Exception:
        return None


def load_key(cfg):
    """key 解析：环境变量优先 → key_file（自动识别 JSON auth 或 YAML credentials）→ 兜底 opencode auth.json（兼容旧环境）。

    优先级：
      1. key_env 环境变量（如 DEEPSEEK_API_KEY）
      2. key_file 指向的文件：先试 JSON（auth.json 结构，key_path 如 'deepseek.key'），
         再试 YAML（.credentials.yaml 结构，key_path 如 'DEEPSEEK_API_KEY'）
      3. 兜底：~/.local/share/opencode/auth.json（旧环境兼容）
    """
    env = cfg.get("key_env")
    if env:
        v = os.environ.get(env)
        if v:
            return v
    key_file = cfg.get("key_file")
    key_path = cfg.get("key_path", "")
    if key_file:
        path = os.path.expanduser(key_file)
        if os.path.exists(path):
            # 先按 JSON 解析（auth.json 风格）
            try:
                data = json.load(open(path, encoding="utf-8"))
                node = data
                for part in key_path.split("."):
                    node = node.get(part) if isinstance(node, dict) else None
                    if node is None:
                        break
                if isinstance(node, str) and node:
                    return node
            except Exception:
                pass
            # 再按 YAML 单层解析（.credentials.yaml 风格，key_path 直接是键名）
            if key_path:
                v = _load_key_from_yaml(path, key_path)
                if v:
                    return v
    # 兜底：opencode auth.json（旧环境）。key 名兼容两种：config 的 key_path（如
    # 'DEEPSEEK_API_KEY'）与旧 auth.json 结构（'deepseek.key' / 'deepseek.apiKey'）。
    try:
        alt = os.path.expanduser("~/.local/share/opencode/auth.json")
        if os.path.exists(alt):
            data = json.load(open(alt, encoding="utf-8"))
            for candidate in (key_path, "deepseek.key", "deepseek.apiKey"):
                if not candidate:
                    continue
                node = data
                for part in candidate.split("."):
                    node = node.get(part) if isinstance(node, dict) else None
                    if node is None:
                        break
                if isinstance(node, str) and node:
                    return node
    except Exception:
        pass
    return None


def http_json(url, body=None, headers=None, timeout=60, method=None):
    """urllib 封装：返回 (status, json|text)。body 为 dict 时自动 JSON 序列化。"""
    data = None
    hdrs = dict(headers or {})
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        # Local model requests must never follow redirects or inherit a system proxy.
        open_url = urllib.request.urlopen
        if is_loopback_url(url):
            open_url = urllib.request.build_opener(
                urllib.request.ProxyHandler({}), _NoRedirect()
            ).open
        with open_url(req, timeout=timeout) as resp:
            raw = resp.read()
            try:
                return resp.status, json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                return resp.status, raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, raw
    except Exception as e:
        return None, {"error": "%s: %s" % (type(e).__name__, str(e))}


class Provider:
    """基类。子类覆盖 kind 与 run()。"""

    kind = "base"

    def __init__(self, cfg):
        self.cfg = cfg
        self.id = cfg["id"]

    def is_available(self):
        return True

    def run(self, payload):
        raise NotImplementedError

    def ok(self, data, cost_cny=0.0, tokens=0):
        return {"ok": True, "data": data, "error": None,
                "usage": {"cost_cny": cost_cny, "tokens": tokens}}

    def fail(self, err):
        return {"ok": False, "data": None, "error": err,
                "usage": {"cost_cny": 0.0, "tokens": 0}}
