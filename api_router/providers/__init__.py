# -*- coding: utf-8 -*-
"""providers 包：注册表 + 工厂。"""
from .base import Provider
from .llm import LLMProvider
from .image import ScriptImageProvider
from .search import AnysearchProvider, TavilyProvider, JinaProvider
from .ocr import ImgOcrProvider
from .session import SessionProvider

_PROVIDER_CLASSES = {
    "openai": LLMProvider,
    "ollama": LLMProvider,
    "script": ScriptImageProvider,
    "anysearch_mcp": AnysearchProvider,
    "tavily": TavilyProvider,
    "jina": JinaProvider,
    "imgocr": ImgOcrProvider,
    "session": SessionProvider,
}


def build_provider(cfg):
    cls = _PROVIDER_CLASSES.get(cfg["kind"])
    if cls is None:
        raise ValueError("未知 provider kind: %s" % cfg["kind"])
    return cls(cfg)
