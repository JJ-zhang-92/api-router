# -*- coding: utf-8 -*-
"""Search provider（批次 1c）：Anysearch MCP → Tavily REST → Jina Reader。

payload 契约: {"query": str, "max_results": int}
返回 data: {"results": [{"title","url","content"}], "provider": id}
"""
import json
import re
import urllib.parse
import urllib.request
from .base import Provider, http_json, load_key


def _parse_mcp_response(raw):
    """http_json 已解析 JSON → 直接返回；SSE（text/event-stream）→ 取最后一个 data: 行。"""
    if isinstance(raw, dict):
        return raw
    text = raw if isinstance(raw, str) else raw.decode("utf-8", "replace")
    if text.lstrip().startswith("{"):
        try:
            return json.loads(text)
        except Exception:
            pass
    last = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("data:"):
            try:
                last = json.loads(line[5:].strip())
            except Exception:
                continue
    return last


class AnysearchProvider(Provider):

    kind = "anysearch_mcp"
    _session_initialized = False

    def _rpc(self, method, params):
        url = self.cfg["url"]
        headers = {"X-Anysearch-Client": "mcp/1.0.0",
                   "Accept": "application/json, text/event-stream"}
        status, data = http_json(url, body={"jsonrpc": "2.0", "id": 1, "method": method,
                                            "params": params or {}},
                                 headers=headers, timeout=60)
        if status != 200:
            return {"error": "HTTP %s" % status}
        return _parse_mcp_response(data) or {"error": "无法解析 MCP 响应"}

    def is_available(self):
        resp = self._rpc("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "apirouter", "version": "0.1.0"},
        })
        ok = isinstance(resp, dict) and "result" in resp and "error" not in resp
        if ok:
            self._session_initialized = True
        return ok

    def run(self, payload):
        query = payload.get("query")
        if not query:
            return self.fail("payload 缺少 query")
        if not self._session_initialized:
            init = self._rpc("initialize", {
                "protocolVersion": "2024-11-05", "capabilities": {},
                "clientInfo": {"name": "apirouter", "version": "0.1.0"}})
            if "error" in init:
                return self.fail(str(init["error"]))
            self._session_initialized = True
        call = self._rpc("tools/call", {
            "name": "search",
            "arguments": {"query": query, "max_results": payload.get("max_results", 5)}})
        return self._to_results(call)

    def _to_results(self, call):
        if not isinstance(call, dict) or "error" in call:
            return self.fail(str(call.get("error", "调用失败")))
        content = call.get("result", {}).get("content", [])
        text = "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
        results = []
        try:
            parsed = json.loads(text)
            items = parsed.get("results", parsed if isinstance(parsed, list) else [])
            for it in items[:10]:
                if isinstance(it, str):
                    results.append({"title": "", "url": it, "content": it})
                elif isinstance(it, dict):
                    results.append({"title": it.get("title", ""), "url": it.get("url", ""),
                                    "content": it.get("content") or it.get("snippet") or it.get("description") or ""})
        except Exception:
            results = [{"title": "", "url": "", "content": text[:1000]}]
        if not results:
            return self.fail("无搜索结果")
        return self.ok({"results": results, "provider": "anysearch"})


class TavilyProvider(Provider):

    kind = "tavily"

    def is_available(self):
        return load_key(self.cfg) is not None

    def run(self, payload):
        query = payload.get("query")
        if not query:
            return self.fail("payload 缺少 query")
        key = load_key(self.cfg)
        if not key:
            return self.fail("缺少 TAVILY_API_KEY")
        status, data = http_json(self.cfg["url"], body={
            "api_key": key, "query": query,
            "max_results": payload.get("max_results", 5),
            "search_depth": "basic"}, timeout=60)
        if status != 200:
            return self.fail("HTTP %s: %s" % (status, str(data)[:200]))
        results = [{"title": r.get("title", ""), "url": r.get("url", ""),
                    "content": r.get("content", "")} for r in data.get("results", [])]
        if not results:
            return self.fail("无搜索结果")
        return self.ok({"results": results, "provider": "tavily"})


class JinaProvider(Provider):

    kind = "jina"

    def is_available(self):
        return True

    def run(self, payload):
        query = payload.get("query")
        if not query:
            return self.fail("payload 缺少 query")
        target = "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(query)
        status, data = http_json(self.cfg["url"] + "/" + target, timeout=60)
        if status != 200:
            return self.fail("HTTP %s: %s" % (status, str(data)[:150]))
        text = data if isinstance(data, str) else str(data)
        links = re.findall(r'href="(http[^"]+)"[^>]*class="result__a"[^>]*>(.*?)</a>', text)
        snips = re.findall(r'class="result__snippet"[^>]*>(.*?)</a>', text)
        results = []
        for i, (url, title) in enumerate(links[:5]):
            if "duckduckgo.com" in url or "uddg=" not in url:
                continue
            m = re.search(r"uddg=([^&]+)", url)
            real = urllib.parse.unquote(m.group(1)) if m else url
            results.append({"title": re.sub(r"<[^>]+>", "", title),
                            "url": real,
                            "content": re.sub(r"<[^>]+>", "", snips[i]) if i < len(snips) else ""})
        if not results:
            return self.fail("无搜索结果")
        return self.ok({"results": results, "provider": "jina"})
