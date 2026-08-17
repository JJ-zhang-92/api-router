# -*- coding: utf-8 -*-
"""hit/miss 审计记账器（api_router U1）。

record(cfg, entry) 把调用方填好的 entry 追加一行 JSON 到日志文件。
enabled=false 直接返回；写失败只警告不阻塞主流程。价格常量表 PRICES
供调用方自行算 cost（元/百万 tokens），本模块不主动计算。

⚠ 审计行只记 token 计数与成本，不含 prompt 内容明文（prompt 字段为 token 数而非文本）。
处理敏感数据（客户/案件/隐私）时仍应注意：日志为本地明文 JSONL，provider/model/ts
等元信息会落盘，如需完全隐藏请勿开启审计，或自行脱敏后再记账。

信任边界：log 路径来自本地受信配置（config.json），本模块不对外部输入开放。
"""
import json
import os
import sys

# 审计记账权威价（DeepSeek 官方价目 2026-08-14，命中/未命中/输出，元/百万 tokens）；
# config.json 的 cost_in/cost_out 仅用于路由排序（估计值），两者用途不同勿混用。
# 未覆盖的 provider（mimo/ollama）审计 cost 记 0，hit/miss/rate 仍准确记录。
PRICES = {
    "deepseek-pro":   {"hit": 0.025, "miss": 3.0, "out": 6.0},
    "deepseek-flash": {"hit": 0.02,  "miss": 1.0, "out": 2.0},
}


def record(cfg, entry):
    """把 entry 序列化为一行 JSON 追加到审计日志。写失败仅打印 stderr 警告。"""
    audit = (cfg or {}).get("audit") or {}
    if not isinstance(audit, dict):
        return
    if not audit.get("enabled"):
        return
    log = audit.get("log")
    if not log:
        return
    path = os.path.expanduser(log)
    try:
        dirpath = os.path.dirname(path)
        if dirpath:
            os.makedirs(dirpath, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except TypeError as e:
        sys.stderr.write("api_router audit 审计序列化失败（含不可序列化值）: %s: %s (path: %s)\n"
                         % (type(e).__name__, e, path))
    except OSError as e:
        sys.stderr.write("api_router audit 审计日志写入失败: %s: %s (path: %s)\n"
                         % (type(e).__name__, e, path))
