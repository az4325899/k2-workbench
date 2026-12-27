"""End-to-end size contract for standalone image super-resolution, no GPU."""
import json

import pytest
from test_hires_upload import env, picture


def _tile_probe(path, timeout=0):
    assert path == "/object_info/SplitImageToTileList"
    required = {k: [] for k in ("image", "tile_width", "tile_height", "overlap")}
    return {"SplitImageToTileList": {"input": {"required": required}}}


@pytest.mark.parametrize("mode,src,target", [
    ("seedvr2", (768, 512), (16384, 10922)),
    ("seedvr2", (1920, 1080), (15360, 8640)),
    ("kandinsky", (1000, 1000), (16384, 16384)),
    ("kandinsky", (384, 1024), (3072, 8192)),
    ("kandinsky", (5120, 2880), (16384, 9216)),
])
def test_named_size_api_preview_and_frozen_graph(env, monkeypatch, mode, src, target):
    monkeypatch.setattr(env.core, "comfy_probe", _tile_probe)
    request = dict(env.req, mode=mode, scale=1.35, longEdge=max(target))
    preview = env.client.post("/api/images/hires-plan", json=dict(request, width=src[0], height=src[1])).json()
    assert preview["size"] == list(target) and preview["tiles"] > 1
    response = env.send(request, picture(size=src))
    assert response.status_code == 200, response.text
    task, = response.json()["tasks"]
    row = env.db.q("SELECT * FROM tasks WHERE id=?", (task,), one=True)
    snap = json.loads(row["snapshot"])
    layout = snap["hires"]["tileLayout"]
    assert layout["width"] == row["w"] == target[0]
    assert layout["height"] == row["h"] == target[1]
    assert preview["tiles"] == layout["count"] == layout["rows"] * layout["cols"]
    assert snap["hires"]["longEdge"] == max(target)
    assert max(layout["tileW"], layout["tileH"]) <= (1536 if mode == "seedvr2" else 2048)
    nodes = list(snap["workflow"].values())
    names = [node["class_type"] for node in nodes]
    assert names.count("LoadImage") == 1
    for name in ("SaveImage", "ImageCrop", "SplitImageToTileList",
                 "KSampler" if mode == "seedvr2" else "KandinskyImageSRUpscale"):
        assert names.count(name) == layout["rows"]
    from hires_tiles import boxes
    f = layout["factor"]
    coords = boxes(layout)
    assert [n["inputs"]["y"] * f for n in nodes if n["class_type"] == "ImageCrop"] == [
        b[1] for b in coords[::layout["cols"]]]
    for n in nodes:
        if n["class_type"] == "SplitImageToTileList":
            config = n["inputs"]
            strip = dict(width=target[0]//f, height=layout["tileH"]//f, tileW=config["tile_width"],
                         tileH=config["tile_height"], overlap=config["overlap"])
            assert [b[0] * f for b in boxes(strip)] == [b[0] for b in coords[:layout["cols"]]]


@pytest.mark.parametrize("mode", ["kandinsky", "seedvr2"])
def test_progressive_upscale_without_target_and_16k_limit(env, mode):
    def plan(w, **kwargs):
        return env.client.post("/api/images/hires-plan",
                               json=dict(width=w, height=w//2, mode=mode, scale=2, **kwargs))
    for w in (4096,8192):
        assert plan(w).json()["size"] == [w*2,w]
    for bad in [plan(8193), plan(16385), plan(8192,longEdge=4096), plan(1024,longEdge=32768)]:
        assert bad.status_code == 422
    assert plan(1024, longEdge=4096).json()["tiles"] == 1


def test_legacy_diffusion_does_not_inherit_large_image_limits(env):
    for mode in ("latent","pixel"):
        for req in [dict(width=512, height=768, longEdge=16384),
                    dict(width=4096, height=1024, scale=2, upMax=16384),
                    dict(width=8192, height=4096)]:
            assert env.client.post("/api/images/hires-plan", json=dict(mode=mode, **req)).status_code == 422


def test_missing_comfy_split_node_no_writes(env, monkeypatch):
    monkeypatch.setattr(env.core, "comfy_probe", lambda *a,**kw: {})
    result = env.send(dict(env.req, longEdge=8192))
    assert result.status_code == 409 and "SplitImageToTileList" in result.text
    assert not env.folder.exists() and not env.db.q("SELECT id FROM tasks")
