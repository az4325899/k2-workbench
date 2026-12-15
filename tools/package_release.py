"""Build an offline Windows update + fresh installation from Git and a clean Vite build."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import zipfile

if __package__:
    from . import local_update as update
else:
    import local_update as update


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(update.SOURCE), *args])


def launcher(mode: str) -> bytes:
    cmd = r'''@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0"
set "SCRIPT=%~dp0k2-workbench\tools\local_update.py"
if not exist "%SCRIPT%" (
  echo Extract the complete ZIP to a separate folder first.
  pause
  exit /b 1
)
if defined STUDIO_PYTHON goto use_python
where python >nul 2>nul
if errorlevel 1 goto use_py
python -c "import sys;sys.exit(sys.version_info[:2] < (3,10))" >nul 2>nul
if errorlevel 1 goto use_py
set "STUDIO_PYTHON=python"
:use_python
"%STUDIO_PYTHON%" -B -X utf8 "%SCRIPT%" MODE %*
goto done
:use_py
py -3 -B -X utf8 "%SCRIPT%" MODE %*
:done
set "result=%errorlevel%"
if not "%result%"=="0" echo Operation failed. If using a virtual environment, set STUDIO_PYTHON first.
pause
exit /b %result%
'''
    return cmd.replace(" MODE ", f" {mode} ").replace("\n", "\r\n").encode("ascii")


def build(output: Path, base: str, search_root: str):
    root = update.SOURCE
    if git("status", "--porcelain", "--untracked-files=no").strip():
        raise ValueError("请先在本地提交待打包的修改。")
    base = git("rev-parse", "--verify", f"{base}^{{commit}}").decode().strip()
    old = set(git("ls-tree", "-r", "--name-only", base).decode().splitlines())
    old_app = git("show", base + ":app.py").decode()
    prev = re.search(r'(?m)^APP_VERSION = "([\w.\-]+)"', old_app)[1]
    v = update.version(root)
    if json.loads((root / "web/package.json").read_text("utf-8"))["version"] != v:
        raise ValueError("前后端版本号不一致")
    paths = set(git("ls-files").decode().splitlines())
    dist = root / "dist"
    entry = (dist / "index.html").read_text("utf-8")
    paths.add("dist/index.html")
    paths.update("dist/" + p for p in ("favicon.svg", "icons.svg") if (dist / p).is_file())
    for asset in (dist / "assets").iterdir():
        if re.fullmatch(r"[\w.\-]+\.(css|js|svg|woff2?)", asset.name):
            paths.add("dist/assets/" + asset.name)
    for asset in re.findall(r'(?:src|href)="\./(assets/[^"]+)"', entry):
        if "dist/" + asset not in paths:
            raise ValueError(f"未找到构建产物 {asset}")
    manifest = {"version": v, "base": prev, "revision": git("rev-parse", "HEAD").decode().strip(),
                "baseRevision": base, "files": {}}
    if search_root:
        manifest["searchRoot"] = search_root
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name in sorted(paths):
            if name.startswith((".", "docs/", "web/.")) or name.endswith("-REPORT.md"):
                continue
            data = (root / name).read_bytes()
            z.writestr("k2-workbench/" + name, data)
            if name in {"LICENSE", "README.md"} or name.startswith(("web/README", "web/index", "web/tsconfig",
                                                                   "web/vite", "web/public/")):
                continue
            update.safe(root, name)
            old_hash = update.comparable(git("show", base + ":" + name)) if name in old else None
            manifest["files"][name] = dict(sha=update.sha(data), base=old_hash,
                                           changed=old_hash != update.comparable(data))
        update.verify(root, manifest)
        z.writestr("install.json", json.dumps(manifest, indent=2, ensure_ascii=False))
        for mode in ["Check", "Update", "Rollback"]:
            z.writestr(mode + ".bat", launcher(mode.lower()))
        guide = (root / "tools/UPDATE.zh.txt").read_text("utf-8")
        z.writestr("使用说明.txt", (f"Krea Studio v{prev} → v{v}\n查找起点  {search_root or '运行时指定'}\n\n" +
                               guide).replace("\n", "\r\n").encode("utf-8-sig"))
    print(f"{output}  SHA256 {update.sha(output.read_bytes())}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--base", required=True, help="Previous release commit")
    parser.add_argument("--target", default="", help="Optional local search root, for private packages only")
    p = parser.parse_args()
    build(p.output, p.base, p.target)
