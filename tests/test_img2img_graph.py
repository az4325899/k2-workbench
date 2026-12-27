"""Offline checks for whole-frame image-to-image generation and replay."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import workflow_builder as wb


DIGEST = "ab" * 32
IMAGE = dict(input=f"studio_img2img/{DIGEST}.png", sha256=DIGEST, sourceImageId=None,
             fromW=1280, fromH=720, w=1280, h=720, strength=0.4)
BASE = dict(unet="base.safetensors", clip="text", vae="main-vae", cfg=1.7, steps=12,
            sampler="er_sde", scheduler="simple", denoise=0.4, upMode="direct", up=1)
LORAS = [dict(name="a", weight=0.54, clipWeight=0.35), dict(name="b", weight=0.12)]


def build(img=IMAGE, **settings):
    snap = dict(BASE, img2img=img, **settings)
    return wb.build_workflow(snap, "daylight", "fog", 0, img["w"], img["h"], img["w"], img["h"],
                             LORAS, "studio/test")


def inputs(graph, cls):
    node, = [n for n in graph.values() if n["class_type"] == cls]
    return node["inputs"]


def test_same_size_uses_source_pixels_without_crop_or_resize():
    graph = build()
    assert not {"EmptyLatentImage", "ImageScale", "LatentUpscale", "LatentUpscaleBy"}.intersection(
        n["class_type"] for n in graph.values())
    assert inputs(graph, "SaveImage") == {"images": ["8", 0], "filename_prefix": "studio/test"}
    assert inputs(graph, "VAEDecode") == {"samples": ["7", 0], "vae": ["3", 0]}
    sampler = inputs(graph, "KSampler")
    assert (sampler["positive"], sampler["negative"]) == (["4", 0], ["5", 0])
    assert graph["4"]["inputs"] == {"clip": ["30", 1], "text": "daylight"}
    assert graph["5"]["inputs"] == {"clip": ["30", 1], "text": "fog"}
    assert sampler["model"] == ["31", 0] and graph["31"]["inputs"]["model"] == ["30", 0]
    encoder = graph[sampler["latent_image"][0]]
    assert encoder["class_type"] == "VAEEncode" and encoder["inputs"]["vae"] == ["3", 0]
    assert graph[encoder["inputs"]["pixels"][0]] == {"class_type": "LoadImage", "inputs": {"image": IMAGE["input"]}}
    assert wb.sampling_stages(graph) == [dict(node="7", seed=0, steps=12, denoise=0.4, cfg=1.7,
                                              sampler="er_sde", scheduler="simple", negativeMode="text")]


@pytest.mark.parametrize("mode", ["direct", "latent", "seedvr2", "kandinsky"])
def test_whole_image_resize_overrides_legacy_upscale_settings_and_extreme_canvas(mode):
    meta = dict(IMAGE, w=2048, h=384, strength=0.64, sourceImageId=8)
    snap = dict(BASE, img2img=meta, upMode=mode, upPasses=4)
    assert wb.extreme_canvas(snap, 2048, 384, 2048, 384) is None
    graph = build(meta, upMode=mode, upPasses=4, up=1.5, disableNeg=True, unet="base.gguf")
    assert inputs(graph, "UnetLoaderGGUF")["unet_name"] == "base.gguf"
    assert inputs(graph, "KSampler")["denoise"] == 0.64
    assert wb.sampling_stages(graph)[0]["negativeMode"] == "zero"
    resize = inputs(graph, "ImageScale")
    assert resize == dict(width=2048, height=384, crop="disabled", upscale_method="lanczos", image=resize["image"])
    assert graph[resize["image"][0]]["class_type"] == "LoadImage"
    assert graph[inputs(graph, "VAEEncode")["pixels"][0]]["inputs"] == resize
    assert not any(n["class_type"].startswith(("Empty", "LatentUpscale", "SeedVR2", "Kandinsky"))
                   for n in graph.values())


def test_replay_keeps_source_and_syncs_snapshot_to_actual_params():
    graph = build(dict(IMAGE, w=640, h=480))
    original = deepcopy(graph)
    replay = wb.replay_workflow(graph, 77, "studio/redo", [])
    assert graph == original
    assert inputs(replay, "LoadImage") == inputs(graph, "LoadImage")
    assert inputs(replay, "ImageScale") == inputs(graph, "ImageScale")
    assert inputs(replay, "KSampler")["model"] == ["1", 0]
    assert replay["4"]["inputs"]["clip"] == ["2", 0]
    assert inputs(replay, "SaveImage")["filename_prefix"] == "studio/redo"
    old = dict(hires={"scale": 2}, img2img=dict(IMAGE, w=640, h=480, strength=0.9),
               workflow=replay, denoise=1.0, seed=0)
    actual = wb.effective_snapshot(old)
    assert "hires" not in actual and actual["img2img"]["sha256"] == DIGEST
    assert actual["denoise"] == actual["img2img"]["strength"] == 0.4
    assert actual["seed"] == actual["img2img"]["seed"] == 77
    assert old["img2img"]["strength"] == 0.9 and old["seed"] == 0


@pytest.mark.parametrize("bad", [
    {"input": "../wrong.png"}, {"sha256": "00" * 32}, {"w": 1288}, {"fromH": 0},
    {"strength": False}, {"strength": 0}, {"strength": 1.01}, {"strength": float("nan")},
])
def test_invalid_input_does_not_fall_back_to_text_generation(bad):
    with pytest.raises(ValueError, match="图生图"):
        build(dict(IMAGE, **bad))


def test_legacy_init_image_continues_to_use_its_original_two_extra_passes():
    snap = dict(BASE, initImage="studio_up_old.png", upMode="latent", upPasses=4, upPassFactor=1.35)
    graph = wb.build_workflow(snap, "daylight", "fog", 7, 640, 480, 640, 480, [], "studio/old")
    assert inputs(graph, "LoadImage") == {"image": "studio_up_old.png"}
    assert [s["seed"] for s in wb.sampling_stages(graph)] == [7, 24]
    assert sum(n["class_type"] == "LatentUpscaleBy" for n in graph.values()) == 2
