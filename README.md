# api-router — 统一 API 路由调度层

按需求自动/手动切换外部 API 的薄调度层：**LLM（DeepSeek/MiMo/Ollama）、生图（SiliconFlow/ComfyUI）、搜索（Anysearch/Tavily/Jina）、OCR（本地流水线）**。

## 设计

路由顺序：

```
router.call(ability, payload, constraints?)
 ① 显式 privacy / offline 约束优先，force 不能指定不符合要求的服务
 ② 中文规则表 ── 安全档(privacy/offline) 优先于 常规档(quality/cost)
 ③ 本地 7B 初判 ── 规则未命中 → 本地 Ollama 判档（config 可关）
 ④ 默认 → default 档
 → 主 API 失败自动 fallback 到链上下一家 → 全部失败返回 ok=False
```

四档路由：

| 档位 | 触发示例 | 动作 |
|---|---|---|
| **privacy**（最高优先） | 客户、案件、身份证、保密、隐私、内部、合同 | 只在允许的本地服务中选择，无可用服务时返回失败 |
| **offline**（次高优先） | 离线、无网、本地处理、不上传 | 全部走本地（Ollama/ComfyUI/本地 OCR） |
| **quality** | 专利、投标、法律意见、定稿、对外发布、要准 | 高质量模型 + 深思考 |
| **cost** | 初稿、草稿、批量、翻译、汇总、快速、试试 | 低成本模型 |

## 安装

**方式一：pip 安装（推荐）**

```bash
pip install .
```

**方式二：全局 .pth 指针（零拷贝，任意环境 import）**

```bash
python install_global.py              # 扫描已知环境
python install_global.py --scan <dir> # 追加扫描目录下的 venv
python install_global.py --uninstall  # 移除所有已安装的 .pth
```

## 快速开始

```python
from api_router import call

call("llm", {"messages": [{"role": "user", "content": "你好"}]})                       # 自动路由
call("llm", {"messages": [...]}, {"force": "deepseek-flash"})                          # 人工指定
call("llm", {"messages": [...]}, {"privacy": True})                                    # 强制本地
call("llm_session", {"system": "", "messages": [...]}, {"offline": True})              # 会话与重试均限本地
call("search", {"query": "DeepSeek 最新消息", "max_results": 5})                       # Anysearch→Tavily→Jina
call("image", {"prompt": "卡通猫", "out": "/tmp/cat.png", "size": "1024x1024"})        # SiliconFlow→ComfyUI
```

CLI（任意目录）：`python -m api_router llm '{"messages":[{"role":"user","content":"你好"}]}'`

### 本地处理的边界

需要限制外发时，请显式传入 `privacy=True` 或 `offline=True`。这两项优先于 legacy 模式、force 和自动分类。指定的服务不在对应本地链中，或本地链不可用时，检查返回的 `ok=False` 和 `error`。常规模式的关键词判断不能替代显式约束。

本地路由允许回环地址上的本地 Ollama、配套的 ComfyUI 和 OCR 脚本。多轮会话在选择底层模型和重试时也遵守限制。路由器无法管理外部脚本、用户自定义工具或本机服务内部的联网行为，请只配置可信的本地实现。

`max_cost_cny=0` 采用保守的本地路由。正数金额不是硬性费用上限。使用普通路由时，请单独确认供应商计费。

## 凭证规范

**config.json 绝不写明文 key**。加载优先级：

1. 环境变量（`key_env` 字段，如 `DEEPSEEK_API_KEY`）
2. `key_file`/`key_path` 指向的文件：JSON（auth.json 结构）或 YAML（`.credentials.yaml` 风格）
3. 兜底 `~/.local/share/opencode/auth.json`（旧环境兼容）

## 配置

`config.json` 是唯一策略源（rules/成本表/路由表均为数据，改动即生效，`reload_config()` 可热载）：

- `abilities.<name>.providers` — 供应商列表（`kind`: openai / ollama / script / tavily / jina / imgocr …）
- `abilities.<name>.routes` — 四档路由链（quality/cost/privacy/offline/default），主失败自动 fallback
- `rules` — 中文触发词 → 档位映射（安全档优先）
- `mode: "legacy"` — 一行回退到各能力默认主 API（最差情况备份）
- `judge.auto_7b` — 规则未命中时用本地 7B 判档（可关）

新增 API（接口零改动）：config 加 provider 行（L1）→ 或再加 `providers\<name>.py` 薄封装（L2/L3），每级跑 `python selftest.py` 验证。

## 自检

在仓库根目录运行 `python -m unittest discover -s api_router/tests -v`。回归测试模拟模型服务，不需要 API 密钥。

```bash
python selftest.py            # 决策 + llm_session 纪律单测（mock，不烧钱）
python selftest.py --legacy   # + legacy 回归
python selftest.py --live     # + 真调用冒烟（几分钱）
```

## 审计记账（默认关）

config.json `audit` 段开启后，每笔 LLM / llm_session 调用追加一行 JSONL（`{ts, ability, provider, model, prompt(计数), hit, miss, out, rate, cost}`）。**只记 token 计数与成本，不含 prompt 明文**。处理敏感数据时建议保持关闭。

## 设计文档

见 [docs/specs/2026-08-14-api-router-2.0-design.md](docs/specs/2026-08-14-api-router-2.0-design.md)。

## 许可

[MITNC-1.0（MIT + NO CLAUDE）](LICENSE)。
