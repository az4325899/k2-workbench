"""离线验证已解压的发行目录。用法：python tools/smoke_release.py <工作台目录>"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import site
import stat
import subprocess
import sys
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit


def _check(condition, message):
    if not condition:
        raise RuntimeError(message)


def _copy_code(root: Path, stage: Path):
    """只取应用源码和构建产物。跳过链接、目录联接、用户数据和配置。"""
    def plain(path):
        meta = path.lstat()
        return not (stat.S_ISLNK(meta.st_mode) or
                    getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)

    _check((root / "dist").is_dir() and plain(root / "dist"), "根目录缺少 dist")
    stage.mkdir()
    for src in root.glob("*.py"):
        if plain(src) and src.is_file():
            shutil.copyfile(src, stage / src.name)
    _check((stage / "app.py").is_file(), "根目录缺少 app.py")
    # 只复制构建目录中标准的 Vite 入口和静态资源，安装目录里的其他文件一律不带入。
    asset_types = {".css", ".js", ".mjs", ".woff", ".woff2", ".ttf", ".svg", ".ico", ".png", ".webp"}
    for folder, dirs, files in os.walk(root / "dist"):
        base = Path(folder)
        dirs[:] = [d for d in dirs if d.lower() != "data" and plain(base / d)
                   and (base != root / "dist" or d == "assets")]
        for name in files:
            src = base / name
            if name != "index.html" and src.suffix.lower() not in asset_types:
                continue
            if plain(src) and src.is_file():
                dst = stage / src.relative_to(root)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
    _check((stage / "dist/index.html").is_file(), "根目录缺少 dist/index.html")


class _Assets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = set()

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "link", "img", "source"}:
            value = dict(attrs).get("href" if tag == "link" else "src")
            if value and not value.startswith(("data:", "#")):
                target = urlsplit(urljoin("http://studio.test/", value))
                _check(target.netloc == "studio.test", f"首页依赖外部资源 {value}")
                self.urls.add(target.path)


async def _verify():
    import httpx
    import core
    import app

    # ASGITransport 不触发后台启动、翻译预热或执行器。真实 HTTP 客户端和派发入口也禁用。
    def forbidden(*args, **kwargs):
        raise RuntimeError("离线验证禁止派发任务或连接 ComfyUI")

    core.comfy = core.comfy_probe = core.comfy_launch = core.SCH.run_batch = forbidden
    core.comfy_models = lambda *args, **kwargs: []
    core.comfy_alive = lambda: False
    core.comfy_system_stats = lambda **kwargs: {}
    transport = httpx.ASGITransport(app=app.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://studio.test", trust_env=False) as client:
        async def request(url, body=None):
            response = await (client.get(url) if body is None else client.post(url, json=body))
            _check(response.status_code == 200, f"{url} 返回 HTTP {response.status_code}")
            return response

        entry = await request("/")
        refs = _Assets()
        refs.feed(entry.text)
        _check(any(u.endswith((".js", ".mjs")) for u in refs.urls), "首页未引用 JS 入口")
        dist = Path("dist").resolve()
        for url in sorted(refs.urls):
            file = (dist / unquote(url).lstrip("/")).resolve()
            _check(file.is_relative_to(dist) and file.is_file(), f"缺少前端资源 {url}")
            response = await request(url)
            _check(response.content and response.content == file.read_bytes(), f"前端资源不匹配 {url}")

        boot = (await request("/api/bootstrap")).json()
        batch = boot["batches"][0]["id"]
        for url in ("/api/trash", "/api/inspiration/categories", "/api/creative/ai/profiles"):
            (await request(url)).json()
        for url in ("/api/gallery/revision", "/api/tasks/page", "/api/gallery/facets?scope=all",
                    "/api/lora/recipe-stats", "/api/maintenance/backups"):
            (await request(url)).json()
        plan = (await request("/api/images/hires-plan", {"width": 1920, "height": 1080, "scale": 2})).json()
        _check(plan["size"] == [3840, 2160] and plan["safe"] and max(plan["sample"]) <= 2880, "安全二采规划异常")

        await request("/api/settings", {"loraMode": "none", "upMode": "direct", "up": 1})
        draw = (await request("/api/inspiration/queue/preview", {
            "batch_id": batch, "items": [{"prompt": "sky", "seed": 0}, {"prompt": "lake"}, {"prompt": "cloud"}],
        })).json()
        seeds = [r["seed"] for r in draw["items"]]
        _check(len(set(seeds)) == 3 and seeds[0] == 0, "抽卡预览的固定或随机种子异常")
        matrix = (await request("/api/matrix/run", {
            "batch": batch, "prompt": "sky", "seed": 0, "dryRun": True,
            "axisX": {"key": "cfg", "values": [1, 1.5]}, "axisY": {"key": "fixed", "values": ["固定"]},
        })).json()
        _check((matrix["rows"], matrix["cols"], matrix["seed"]) == (1, 2, 0), "单变量预览异常")
        body = {"batch": batch, "text": "## 001｜日光\nA clear blue sky over the hills.",
                "multiplicity": 4, "start": False, "ratioMode": "3:2"}
        preview = (await request("/api/import", {**body, "dryRun": True})).json()
        committed = (await request("/api/import", {**body, "previewSeed": preview["previewSeed"],
                                                    "previewHash": preview["previewHash"]})).json()
        tasks = (await request(f"/api/tasks?batch={batch}")).json()["items"]
        _check(committed["added"] == len(tasks) == 4, "未按预览数量导入")
        seeds = [t["seed"] for t in tasks]
        _check(len(set(seeds)) == 4 and seeds == [r["seed"] for r in preview["preview"]], "随机种子重复或预览不一致")
        for task in tasks:
            snap = json.loads(task["snapshot"])
            _check(task["status"] == "pending" and snap["seed"] == task["seed"] and snap["workflow"],
                   "批量导入未正确冻结工作流")


def _child():
    # Windows 的事件循环初始化需要本地 socketpair，创建后再禁止网络访问。
    blocked = []

    def audit(event, args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.gethostbyname"}:
            blocked.append(event)
            raise OSError("离线验证禁止网络访问")

    sys.path.insert(0, str(Path.cwd()))
    loop = asyncio.new_event_loop()
    try:
        sys.addaudithook(audit)
        loop.run_until_complete(_verify())
    finally:
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.run_until_complete(loop.shutdown_default_executor())
        loop.close()
    _check(not blocked, "检测到非预期网络访问")


def smoke(root: Path) -> None:
    """在临时副本中验证安装，失败抛出异常，不导入或修改安装目录中的数据库。"""
    with tempfile.TemporaryDirectory(prefix="studio-smoke-") as tmp:
        work = Path(tmp).resolve()
        stage = work / "studio"
        _copy_code(Path(root).resolve(strict=True), stage)
        keep = {"PATH", "SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC", "LD_LIBRARY_PATH"}
        env = {k: v for k, v in os.environ.items() if k.upper() in keep}
        env.update({k: str(work) for k in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TMP", "TEMP", "TMPDIR")})
        env.update(COMFY_URL="http://127.0.0.1:1", COMFY_DIR=str(work / "comfy"),
                   STUDIO_OUT_DIR=str(work / "output"), STUDIO_LORA_DIR=str(work / "loras"),
                   STUDIO_DB=str(stage / "data/smoke.db"), STUDIO_NO_KEYRING="1", STUDIO_NO_BROWSER="1")
        cmd = [sys.executable, "-I", "-B", "-X", "utf8", "-c",
               "import runpy,sys; sys.path.extend(sys.argv[2:]); runpy.run_path(sys.argv[1])['_child']()",
               str(Path(__file__).resolve())]
        # 兼容 Windows 下 pip --user 安装的依赖，仍忽略 PYTHONPATH 与用户启动脚本。
        if site.ENABLE_USER_SITE and site.getusersitepackages() in sys.path:
            cmd.append(site.getusersitepackages())
        result = subprocess.run(cmd, cwd=stage, env=env, capture_output=True, timeout=60,
                                encoding="utf-8", errors="replace")
        if result.returncode:
            raise RuntimeError("离线验证失败\n" + (result.stderr or result.stdout)[-2000:])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="含 app.py 和 dist 的发行目录")
    smoke(parser.parse_args().root)
    print("OK - Studio release smoke test passed")
