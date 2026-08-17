# -*- coding: utf-8 -*-
"""api_router 全局安装脚本（幂等）——让所有项目的 Python 都能 import api_router。

原理：在目标 Python 环境（全局解释器 / 各项目 venv）的 site-packages 放一个 .pth 文件，
内容指向 api_router 包所在目录（本仓库根）。零拷贝、零依赖、可重复运行。

用法:
  python install_global.py              # 扫描已知环境（全局 + 常见项目 venv）
  python install_global.py --scan <dir> # 追加扫描某个目录下的 venv
  python install_global.py --site <path># 直接给指定 site-packages 安装
  python install_global.py --uninstall  # 移除所有已安装的 .pth
"""
import argparse
import os
import site
import sys

_SOURCE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # 包所在目录（仓库根）
_PTH_NAME = "api_router.pth"

_DEFAULT_ROOTS = [
    os.path.expanduser(r"~\PycharmProjects"),
    os.path.expanduser(r"~\Documents"),
    os.path.expanduser(r"~\projects"),
]

_SKIP_DIRS = ("output", "archive", "node_modules", ".git")


def _site_packages_paths(root, depth=0):
    if depth > 4:
        return
    try:
        entries = os.scandir(root)
    except OSError:
        return
    with entries:
        for e in entries:
            if not e.is_dir() or e.name in _SKIP_DIRS:
                continue
            if e.name in (".venv", "venv", "env"):
                sp = os.path.join(e.path, "Lib", "site-packages")
                if os.path.isdir(sp):
                    yield sp
                continue
            yield from _site_packages_paths(e.path, depth + 1)


def _installed_sites():
    """返回已经装了 .pth 的 site-packages（用于 --uninstall 和状态报告）。"""
    sites = set()
    sites.add(site.getsitepackages()[0] if hasattr(site, "getsitepackages") else None)
    for root in _DEFAULT_ROOTS:
        if os.path.isdir(root):
            for sp in _site_packages_paths(root):
                sites.add(sp)
    return [s for s in sites if s and os.path.exists(os.path.join(s, _PTH_NAME))]


def install(sites):
    for sp in sites:
        pth = os.path.join(sp, _PTH_NAME)
        try:
            with open(pth, "w", encoding="ascii") as f:
                f.write(_SOURCE)
            print("INSTALLED %s -> %s" % (sp, _SOURCE))
        except OSError as e:
            print("FAIL %s: %s" % (sp, e))


def uninstall():
    for sp in _installed_sites():
        try:
            os.remove(os.path.join(sp, _PTH_NAME))
            print("REMOVED %s" % sp)
        except OSError as e:
            print("FAIL %s: %s" % (sp, e))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scan", metavar="DIR", help="额外扫描目录下的 venv")
    ap.add_argument("--site", metavar="SITE_PACKAGES", help="直接指定 site-packages")
    ap.add_argument("--uninstall", action="store_true", help="移除所有已安装 .pth")
    args = ap.parse_args()

    if args.uninstall:
        uninstall()
        return

    sites = set()
    try:
        import sysconfig
        sites.add(sysconfig.get_paths()["purelib"])
    except Exception:
        pass
    roots = list(_DEFAULT_ROOTS)
    if args.scan:
        roots.append(args.scan)
    for root in roots:
        if os.path.isdir(root):
            for sp in _site_packages_paths(root):
                sites.add(sp)
    if args.site:
        sites.add(args.site)
    sites.discard(None)
    if not sites:
        print("未发现任何 Python 环境")
        return
    install(sorted(sites))
    print("\n完成。任意项目内直接 `import api_router` 即可（无需 sys.path hack）。")


if __name__ == "__main__":
    main()
