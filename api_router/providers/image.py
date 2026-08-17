# -*- coding: utf-8 -*-
"""Image provider（批次 1b）：薄封装调现有 genimage.py（SiliconFlow）与 genimage_comfy.py（ComfyUI）。

payload 契约: {"prompt": str, "out": 输出路径, "size": "1024x1024", "model_hint": 可选}
"""
import os
import subprocess
import sys
from .base import Provider

_TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ScriptImageProvider(Provider):

    kind = "script"

    def _script_path(self):
        return os.path.join(_TOOLS, self.cfg["script"])

    def is_available(self):
        if self.cfg["script"] == "genimage_comfy.py":
            try:
                import urllib.request
                with urllib.request.urlopen("http://127.0.0.1:8188/object_info", timeout=5) as r:
                    return r.status == 200
            except Exception:
                return False
        secret = os.path.join(_TOOLS, "genimage.secret.json")
        return os.path.exists(secret)

    def run(self, payload):
        prompt = payload.get("prompt")
        out = payload.get("out")
        if not prompt or not out:
            return self.fail("payload 需要 prompt 和 out")
        os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)

        if self.cfg["script"] == "genimage.py":
            cmd = [sys.executable, self._script_path(), "--prompt", prompt, "--out", out]
            if payload.get("size"):
                cmd += ["--size", payload["size"]]
            if payload.get("model_hint"):
                cmd += ["--model", payload["model_hint"]]
        else:
            cmd = [sys.executable, self._script_path(), "--prompt", prompt, "--out", out]
            if payload.get("size") and "x" in payload["size"]:
                w, h = payload["size"].split("x", 1)
                cmd += ["--width", w, "--height", h]

        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=600)
        except subprocess.TimeoutExpired:
            return self.fail("脚本超时（600s）")
        except Exception as e:
            return self.fail("脚本启动失败: %s" % e)

        if proc.returncode != 0 or not os.path.exists(out):
            return self.fail("脚本失败 rc=%s: %s" % (proc.returncode, (proc.stderr or proc.stdout)[-300:]))
        return self.ok({"image_path": out}, cost_cny=self.cfg.get("cost_in", 0.0))
