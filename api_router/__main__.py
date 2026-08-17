# -*- coding: utf-8 -*-
# 让 `python -m api_router` 在 Python 3.11+ 下可用（`-m <package>` 只执行 __main__.py）。
# `llm -`：payload 从 stdin 读取（UTF-8 字节），绕开 Windows 命令行长度上限。
import os
import sys
import tempfile


def _main():
    import traceback
    try:
        _run()
    except Exception:
        tb = traceback.format_exc()
        try:
            with open(os.path.join(tempfile.gettempdir(), "apirouter-traceback.txt"), "w", encoding="utf-8") as _f:
                _f.write(tb)
        except Exception:
            pass
        sys.stderr.write(tb)
        sys.exit(1)


def _run():
    argv = list(sys.argv)
    if len(argv) >= 3 and argv[2] == "-":
        argv[2] = sys.stdin.buffer.read().decode("utf-8")
        sys.argv = argv
    from . import _cli

    _cli()


_main()
