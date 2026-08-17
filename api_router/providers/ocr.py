# -*- coding: utf-8 -*-
"""OCR provider（批次 1d）：薄封装调 projects/img-ocr 本地流水线。

payload 契约: {"image_path": str, "qa": str|None}
返回 data: {"text": str, "csv": 路径|None, "markdown": 路径|None}
"""
import os
import subprocess
import sys
import tempfile
from .base import Provider

# OCR 能力经本地流水线薄封装转发（config.json 的 script_dir 显式配置）；此常量仅为无配置兜底。
_DEFAULT_DIR = os.environ.get("API_ROUTER_TOOLS_DIR", "")


class ImgOcrProvider(Provider):

    kind = "imgocr"

    def is_available(self):
        d = self.cfg.get("script_dir", _DEFAULT_DIR).replace("/", os.sep)
        return os.path.exists(os.path.join(d, self.cfg.get("pipeline", "pipeline.py")))

    def run(self, payload):
        image_path = payload.get("image_path")
        if not image_path or not os.path.exists(image_path):
            return self.fail("payload 缺少存在的 image_path")
        d = self.cfg.get("script_dir", _DEFAULT_DIR).replace("/", os.sep)
        pipeline = os.path.join(d, self.cfg.get("pipeline", "pipeline.py"))

        with tempfile.TemporaryDirectory(prefix="apirouter_ocr_") as tmp:
            cmd = [sys.executable, pipeline, os.path.dirname(os.path.abspath(image_path)), tmp]
            if payload.get("qa"):
                cmd += ["--qa", payload["qa"]]
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True,
                                      encoding="utf-8", timeout=600)
            except subprocess.TimeoutExpired:
                return self.fail("OCR 超时（600s）")
            except Exception as e:
                return self.fail("OCR 启动失败: %s" % e)
            if proc.returncode != 0:
                return self.fail("OCR 失败 rc=%s: %s" % (proc.returncode, (proc.stderr or proc.stdout)[-300:]))

            text = ""
            for f in os.listdir(tmp):
                if f.endswith(".md"):
                    with open(os.path.join(tmp, f), encoding="utf-8") as fh:
                        text = fh.read()
            return self.ok({"text": text, "qa": payload.get("qa")})
