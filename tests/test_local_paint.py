"""Local paint regression without weights, network calls or GPU."""
import io

import pytest
from PIL import Image
from pydantic import ValidationError

import local_paint as paint
import paint_regions
from workflow_builder import hires_plan


def model():
    return dict(unet="krea2.safetensors", clip="krea2-clip.safetensors",
                clipType="krea2", vae="vae.safetensors")


@pytest.mark.parametrize("url", ["http://example.org/", "http://localhost@example.org:8188",
                                 "http://192.168.0.1:8188", "http://localhost.localdomain/",
                                 "file://localhost/", "http://127.0.0.1:99999", "http://user@127.0.0.1"])
def test_remote_rejected_before_loading_models(tmp_path, url):
    with pytest.raises(ValueError, match="本机"):
        paint.ensure_local(url)
    assert not paint.status(tmp_path, url)["ready"]


def test_defaults_and_invalid_settings():
    opts = paint.Options()
    assert opts.strength == 32 and opts.color == 90 and opts.micro == 78 and opts.protect
    assert all((opts.face, opts.eyes, opts.fabric, opts.hair))
    for values in [dict(strength=9), dict(strength=51), dict(strength=23.0), dict(color=101),
                   dict(color=-1), dict(hint="a"*401), dict(loraMode="random"), dict(eyes=1),
                   dict(micro=-1), dict(micro=101), dict(micro=True), dict(workflow={})]:
        with pytest.raises(ValidationError):
            paint.Options(**values)


def test_loras_match_source_order_and_never_replay_embedded_graph():
    fixed = [{"name": "third", "weight": .5}]
    used = [{"name": "first", "weight": .1, "clipWeight": .2},
            {"name": "second", "weight": -.2, "clipWeight": 0}]
    batch = dict(model(), loraFixed=fixed)
    src = dict(model(), loras=used, workflow={"1": {"class_type": "Untrusted"}},
               sampler="er_sde", loraFixed=fixed, unet="source.safetensors")
    opts = paint.Options().model_dump()
    cfg = paint.recipe(src, batch, opts, False)
    assert cfg["unet"] == src["unet"] and cfg["loras"] == used and "workflow" not in cfg
    assert paint.recipe(src, batch, opts, True)["loras"] == []
    assert paint.recipe(src, batch, dict(opts, loraMode="none"), False)["loras"] == []
    assert paint.recipe(src, batch, dict(opts, loraMode="batch"), True)["loras"][0]["name"] == "third"
    with pytest.raises(ValueError, match="没有固定"):
        paint.recipe(src, model(), dict(opts, loraMode="batch"), False)
    with pytest.raises(ValueError, match="权重"):
        paint.recipe(dict(src, loras=[{"name": "a", "weight": "NaN"}]), batch, opts, False)


@pytest.mark.parametrize("size", [(1920, 1536), (1536, 1920)])
def test_8k_flash_vae_grid_avoids_the_1024_peak(size):
    from hires_tiles import boxes
    p = hires_plan(*size, mode="localpaint", long_edge=8192)
    layout = p["tileLayout"]
    assert sorted((p["outW"], p["outH"])) == [6554, 8192]
    assert layout["tileW"] == layout["tileH"] == 1824
    assert layout["count"] == 20 and layout["factor"] == 2
    rects = boxes(layout)
    assert rects[0][:2] == (0, 0) and rects[-1][2:] == (p["outW"], p["outH"])
    assert all(not (n % 2) for r in rects for n in r)
    cfg = paint.recipe({}, model(), paint.Options().model_dump(), True)
    g = paint.build(cfg, "src.png", "regions.png", p, [], paint.Options().model_dump(), "", 20, "studio/sample")
    rows = [n["inputs"] for n in g.values() if n["class_type"] == "ImageCrop"]
    assert [(r["y"], r["height"]) for r in rows] == [
        (top // 2, (bottom - top) // 2) for _, top, _, bottom in rects[::layout["cols"]]]
    # Ordinary upscales and old snapshots use their original dimensions.
    other = hires_plan(*size, mode="kandinsky", long_edge=8192)["tileLayout"]
    assert other["tileW"] == other["tileH"] == 1792
    assert len(boxes(other)) == 20


def test_16k_native_tail_and_region_graph():
    opts = paint.Options(hint="fine glints").model_dump()
    cfg = paint.recipe({}, model(), opts, True)
    p = hires_plan(1920, 1536, mode="localpaint", long_edge=16384)
    assert (p["outW"], p["outH"], p["tileLayout"]["count"]) == (16384, 13108, 63)
    regions = [dict(kind=k, box=[30, 40, 282, 146], slot=i)
               for i, k in enumerate(["hair", "fabric", "face", "eyes"])]
    g = paint.build(cfg, "original.png", "atlas.png", p, regions, opts,
                    "silver hair, blue eyes", 628, "studio/paint_test")
    def nodes(t):
        return [n["inputs"] for n in g.values() if n["class_type"] == t]
    assert nodes("LoadImage") == [{"image": "original.png"}]
    assert nodes("LoadImageMask") == [{"image": "atlas.png", "channel": "red"}]
    assert len(nodes("ImageCompositeMasked")) == len(nodes("CropMask")) == 4
    assert len(nodes("KSampler")) == len(nodes("SeedVR2PostProcessing")) == 4
    assert all(n["color_correction_method"] == "wavelet" for n in nodes("SeedVR2PostProcessing"))
    assert all(n["blend_factor"] == .9 for n in nodes("ImageBlend"))
    for zone in regions:
        s = g[zone["samplerNode"]]["inputs"]
        assert s["seed"] == 628 and s["steps"] == 8 and s["denoise"] <= .32
        text = g[s["positive"][0]]["inputs"]["text"]
        assert "fine glints" in text
        if zone["kind"] == "eyes":
            assert "blue eyes" in text and "silver hair" not in text
            assert zone["referenceScale"] == 4
            assert any(n["scale"] == "x4" for n in nodes("KandinskyImageSRUpscale"))
    assert len(nodes("SaveImage")) > 0
    assert len(nodes("SplitImageToTileList")) >= 1
    with pytest.raises(ValueError, match="8192"):
        hires_plan(8193, 1220, mode="localpaint", long_edge=16384)


@pytest.mark.parametrize("color,blend,correct", [(0, False, False), (50, True, True), (100, False, True)])
def test_color_endpoints(color, blend, correct):
    opts = paint.Options(color=color).model_dump()
    p = hires_plan(400, 302, 1.5, mode="localpaint")
    graph = paint.build(paint.recipe({}, model(), opts, True), "a", "b", p,
                        [dict(kind="scene", box=[0, 0, 400, 302], slot=0)],
                        opts, "", 0, "studio/test")
    types = {n["class_type"] for n in graph.values()}
    assert ("ImageBlend" in types) == blend
    assert ("SeedVR2PostProcessing" in types) == correct


def test_landmark_masks_scale_with_source_and_obey_options():
    np = pytest.importorskip("numpy")
    rgb = np.full((160, 240, 3), 128, dtype=np.uint8)
    fields = np.zeros((6, 160, 240), dtype=np.float32)
    fields[0] = 1
    fields[3, 30:100, 80:160] = 1
    face = dict(cx=120, cy=65, span=74, mid=(120, 51), eyes=[(104, 51), (136, 51)], gap=32)
    opt = paint.Options(face=False, hair=False, fabric=False).model_dump()
    regions, atlas, count = paint_regions.layout(rgb, (960, 640), fields, [face], opt)
    assert count == 1 and [r["kind"] for r in regions] == ["eyes"]
    assert regions[0]["eyeGuide"] == [[round(v / 240, 7), round(51 / 160, 7)] for v in (104, 136)]
    x, y, w, h = regions[0]["box"]
    assert x < 416 < 544 < x+w and y < 204 < y+h
    with Image.open(io.BytesIO(atlas)) as m:
        assert m.mode == "L" and m.getextrema()[0] == 0 and m.getextrema()[1] > 200
    opt["eyes"] = False
    with pytest.raises(ValueError, match="识别"):
        paint_regions.layout(rgb, (960, 640), fields, [face], opt)
    opt["protect"] = False
    background, _, count = paint_regions.layout(rgb, (960, 640), fields, [], opt)
    assert not count and all(r["kind"] == "scene" for r in background)
