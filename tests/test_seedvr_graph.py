"""SeedVR2 and Kandinsky ImageSR graphs, replay and import. No database, model or GPU required."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import seedvr2
import kandinsky
import workflow
import workflow_builder as wb


BASE = dict(unet="main.safetensors", clip="clip", vae="main-vae", cfg=1.5, steps=9,
            upMode="seedvr2", up=1.5, upSteps=1, upDen=0, upPasses=4, upPassFactor=2)
LORA = dict(name="main-style", weight=0.7, clipWeight=0.25)


def main_graph(w=1280, h=720, fw=1920, fh=1080, mode="seedvr2", **settings):
    return wb.build_workflow(dict(BASE, upMode=mode, **settings), "city", "blur", 23, w, h, fw, fh,
                             [LORA], "studio/result")


def one(graph, kind):
    node, = [n["inputs"] for n in graph.values() if n["class_type"] == kind]
    return node


def link(graph, output, kind):
    key, index = output
    assert index == 0 and graph[key]["class_type"] == kind
    return graph[key]["inputs"]


def check_restore(graph, size, seed):
    """Walk the actual saved path so that disconnected nodes cannot satisfy these checks."""
    post = link(graph, one(graph, "SaveImage")["images"], "SeedVR2PostProcessing")
    decoded = link(graph, post["images"], "VAEDecodeTiled")
    sampler = link(graph, decoded["samples"], "KSampler")
    assert (sampler["steps"], sampler["cfg"], sampler["denoise"], sampler["seed"]) == (1, 1, 1, seed)
    assert (sampler["sampler_name"], sampler["scheduler"]) == ("euler", "simple")
    assert link(graph, sampler["model"], "UNETLoader")["unet_name"] == seedvr2.MODEL
    cond = link(graph, sampler["positive"], "SeedVR2Conditioning")
    assert sampler["negative"] == [sampler["positive"][0], 1]
    assert cond["model"] == sampler["model"] and cond["vae_conditioning"] == sampler["latent_image"]
    encoded = link(graph, sampler["latent_image"], "VAEEncodeTiled")
    assert decoded["vae"] == encoded["vae"]
    assert link(graph, encoded["vae"], "VAELoader")["vae_name"] == seedvr2.VAE
    prep = link(graph, encoded["pixels"], "SeedVR2Preprocess")
    assert prep["resized_images"] == post["original_resized_images"]
    scale = link(graph, prep["resized_images"], "ImageScale")
    assert (scale["width"], scale["height"]) == size
    assert not any(n["class_type"].startswith("LatentUpscale") for n in graph.values())
    return scale


def test_seedvr2_replaces_legacy_upscale_and_extra_passes_only():
    assert not wb.validate_upscale(BASE)
    assert wb.validate_upscale(dict(BASE, upMode="latent"))
    assert wb.pass_plan(BASE)["total"] == 2
    assert wb.pass_final_size(BASE, 1920, 1080) == (1920, 1080)
    graph = main_graph()
    scale = check_restore(graph, (1920, 1080), 34)
    assert one(graph, "SeedVR2PostProcessing")["color_correction_method"] == "wavelet"
    assert scale["crop"] == "disabled"
    assert link(graph, scale["image"], "VAEDecode") == {"samples": ["7", 0], "vae": ["3", 0]}
    assert link(graph, graph["7"]["inputs"]["model"], "LoraLoader")["lora_name"] == "main-style"
    first, second = wb.sampling_stages(graph)
    assert (first["seed"], first["steps"], first["negativeMode"]) == (23, 9, "text")
    assert second["engine"] == second["negativeMode"] == "seedvr2"


def test_extreme_canvas_crops_to_requested_frame():
    graph = main_graph(384, 1536, 576, 2304)
    assert graph["6"]["inputs"] == dict(width=512, height=1152, batch_size=1)
    assert check_restore(graph, (576, 2304), 34)["crop"] == "center"


def test_replay_changes_only_base_loras_and_preserves_seed_offset():
    graph = main_graph()
    replay = wb.replay_workflow(graph, 0, "new", [dict(name="other", weight=0.8)])
    check_restore(replay, (1920, 1080), 11)
    assert replay["7"]["inputs"]["seed"] == 0
    assert one(replay, "LoraLoaderModelOnly")["lora_name"] == "other"
    assert replay["4"]["inputs"]["clip"] == ["2", 0]
    assert one(replay, "SaveImage")["filename_prefix"] == "new"
    assert graph == main_graph()


@pytest.mark.parametrize("explicit", [False, True])
def test_gallery_restore_needs_only_the_original_image(explicit):
    plan = wb.hires_plan(1920, 1080, 1.5, rounds=2, mode="seedvr2")
    assert plan["rounds"] == 1 and plan["targets"] == [{"w": 2880, "h": 1620}]
    opts = dict(final_w=3840, final_h=2160) if explicit else {}
    graph = wb.build_hires_workflow({}, "studio_hires/source.png", plan, 0, 0.4, 0.3, 16, 2, "hires", **opts)
    assert one(graph, "SeedVR2PostProcessing")["color_correction_method"] == "wavelet"
    size = (3840, 2160) if explicit else (2880, 1620)
    scale = check_restore(graph, size, 0)
    assert link(graph, scale["image"], "LoadImage")["image"] == "studio_hires/source.png"
    assert not any(n["class_type"].startswith(("CLIP", "Lora")) for n in graph.values())
    assert len(wb.sampling_stages(graph)) == 1
    snap = wb.effective_snapshot({"workflow": graph, "hires": {"sourceImageId": 1}})
    assert snap["hires"]["scaleMode"] == "seedvr2" and snap["steps"] == 1
    check_restore(wb.replay_workflow(graph, 9, "redo"), size, 9)
    with pytest.raises(ValueError, match="LoRA"):
        wb.replay_workflow(graph, 9, "redo", [LORA])
    with pytest.raises(ValueError, match="源作品"):
        wb.build_refine_workflow(graph, None, 7, 512, 512, 9, 1, "refine")
    with pytest.raises(ValueError, match="SeedVR2"):
        workflow.parse_workflow(graph)


def test_derived_workflow_selects_the_base_vae_even_in_reordered_graph():
    graph = dict(reversed(main_graph().items()))
    derived = wb.build_refine_workflow(graph, "src.png", 7, 512, 512, 9, 0.4, "refine")
    assert one(derived, "VAELoader")["vae_name"] == "main-vae"
    assert one(derived, "UNETLoader")["unet_name"] == "main.safetensors"
    assert one(derived, "LoraLoader")["lora_name"] == "main-style"


@pytest.mark.parametrize("ui", [False, True])
@pytest.mark.parametrize("mode", ["seedvr2", "kandinsky"])
def test_import_does_not_apply_restore_model_or_sampler_to_main_stage(ui, mode):
    graph = dict(reversed(main_graph(mode=mode, seedvrColor="lab", seedvrStrength=36).items()))
    if ui:
        nodes, links = [], []
        for key, node in graph.items():
            values, inputs = {}, []
            for name, value in node["inputs"].items():
                if isinstance(value, list):
                    links.append([len(links) + 1, int(value[0]), value[1], int(key), len(inputs)])
                    inputs.append({"name": name, "link": len(links)})
                else:
                    values[name] = value
            if node["class_type"] == "ImageBlend":
                values = [values["blend_factor"], values["blend_mode"]]
            if node["class_type"] == "SeedVR2PostProcessing":
                values = [values["color_correction_method"]]
            nodes.append({"id": int(key), "type": node["class_type"], "widgets_values": values, "inputs": inputs})
        graph = {"nodes": nodes, "links": links}
    parsed = workflow.parse_workflow(graph)
    assert not parsed["warnings"] and not parsed["unsupported"]
    p = parsed["params"]
    assert (p["unet"], p["vae"], p["seed"], p["steps"]) == ("main.safetensors", "main-vae", 23, 9)
    assert (p["upMode"], p["outW"], p["outH"], p["up"]) == (mode, 1920, 1080, 1.5)
    assert parsed["stage2"] == {"upMode": mode}
    assert parsed["prompt"] == {"positive": "city", "negative": "blur"}
    if mode == "seedvr2":
        assert (p["seedvrColor"], p["seedvrStrength"]) == ("lab", 36)
    else:
        assert "seedvrColor" not in p and "seedvrStrength" not in p


@pytest.mark.parametrize("gallery", [False, True])
@pytest.mark.parametrize("color,strength", [
    ("none", 45), ("wavelet", 0), ("wavelet", 1), ("lab", 62), ("adain", 99), ("adain", 100),
])
def test_seedvr_color_strength_blends_two_outputs_of_the_same_decode(gallery, color, strength):
    if gallery:
        graph = wb.build_hires_workflow(
            {}, "studio_hires/src.png", wb.hires_plan(512, 384, mode="seedvr2"), 10, 1, 1, 1, 1, "test",
            seedvr_color=color, seedvr_strength=strength)
    else:
        graph = main_graph(seedvrColor=color, seedvrStrength=strength)
    assert len(wb.sampling_stages(graph)) == (1 if gallery else 2)
    one(graph, "VAEDecodeTiled")
    saved = one(graph, "SaveImage")["images"]
    if color == "none" or strength in (0, 100):
        expected = {"seedvrColor": color if strength else "none", "seedvrStrength": 100}
        assert not any(n["class_type"] == "ImageBlend" for n in graph.values())
        assert one(graph, "SeedVR2PostProcessing")["color_correction_method"] == expected["seedvrColor"]
    else:
        expected = {"seedvrColor": color, "seedvrStrength": strength}
        blend = link(graph, saved, "ImageBlend")
        assert (blend["blend_mode"], blend["blend_factor"]) == ("normal", strength / 100)
        raw = link(graph, blend["image1"], "SeedVR2PostProcessing")
        adjusted = link(graph, blend["image2"], "SeedVR2PostProcessing")
        assert raw["color_correction_method"] == "none"
        assert adjusted == {**raw, "color_correction_method": color}
    assert workflow.seedvr_settings(graph) == expected
    assert workflow.seedvr_settings(wb.replay_workflow(graph, 9, "replay")) == expected
    frozen = {"workflow": graph, **({"hires": {"sourceImageId": 5}} if gallery else {"upMode": "seedvr2"})}
    actual = wb.effective_snapshot(frozen)
    assert {k: actual[k] for k in expected} == expected
    assert "seedvrColor" not in frozen
    if gallery:
        assert {k: actual["hires"][k] for k in expected} == expected
    else:
        parsed = workflow.parse_workflow(graph)["params"]
        assert {k: parsed[k] for k in expected} == expected
    # Existing slider values can be more specific than the graph alone (e.g. wavelet at 0%).
    recorded = wb.effective_snapshot(dict(frozen, seedvrColor=color, seedvrStrength=strength))
    assert (recorded["seedvrColor"], recorded["seedvrStrength"]) == (color, strength)


@pytest.mark.parametrize("strength", [-1, 101, 0.5, True, "25"])
def test_seedvr_rejects_invalid_slider_values_without_affecting_other_modes(strength):
    with pytest.raises(ValueError):
        main_graph(seedvrStrength=strength)
    assert main_graph(mode="kandinsky", seedvrStrength=strength) == main_graph(mode="kandinsky")


def check_kandinsky(graph, size, native):
    final = link(graph, one(graph, "SaveImage")["images"], "ImageScale")
    assert (final["width"], final["height"]) == size
    sr = link(graph, final["image"], "KandinskyImageSRUpscale")
    link(graph, sr["imagesr_model"], "LoadKandinskyImageSR")
    assert sr["scale"] == f"x{native}"
    assert kandinsky.is_graph(graph)
    assert not any(n["class_type"].startswith(("SeedVR2", "LatentUpscale")) for n in graph.values())
    return sr


def test_kandinsky_works_after_base_only_and_replay_does_not_resample_the_restore_node():
    snap = dict(BASE, upMode="kandinsky")
    assert not wb.validate_upscale(snap)
    assert wb.pass_final_size(snap, 1920, 1080) == (1920, 1080)
    graph = main_graph(mode="kandinsky")
    sr = check_kandinsky(graph, (1920, 1080), 2)
    assert one(graph, "KSampler")["seed"] == 23
    replay = wb.replay_workflow(graph, 91, "new", [])
    assert one(replay, "KSampler")["seed"] == 91
    assert one(replay, "KSampler")["model"] == ["1", 0]
    assert check_kandinsky(replay, (1920, 1080), 2) == sr


def test_kandinsky_uses_actual_canvas_for_extreme_aspect_ratio():
    # Requested ratio implies 2x. The actual canvas has a shorter long edge and therefore needs 4x.
    graph = main_graph(384, 1536, 768, 3072, mode="kandinsky")
    assert graph["6"]["inputs"] == dict(width=512, height=1152, batch_size=1)
    assert check_kandinsky(graph, (768, 3072), 4)["image"] == ["8", 0]
    assert one(graph, "ImageScale")["crop"] == "center"
    parsed = workflow.parse_workflow(graph)["params"]
    assert (parsed["upMode"], parsed["outW"], parsed["outH"]) == ("kandinsky", 768, 3072)


@pytest.mark.parametrize("scale,size,native", [(1.5, (1536, 864), 2), (3.0, (3072, 1728), 4),
                                               (4.0, (4096, 2304), 4)])
def test_kandinsky_uses_only_source_pixels_when_upscaling_from_gallery(scale, size, native):
    plan = wb.hires_plan(1024, 576, scale, rounds=2, mode="kandinsky")
    assert plan["rounds"] == 1 and plan["targets"] == [{"w": size[0], "h": size[1]}]
    graph = wb.build_hires_workflow(main_graph(), "studio_hires/src.png", plan, None, None, None, None, None, "test")
    check_kandinsky(graph, size, native)
    assert one(graph, "LoadImage")["image"] == "studio_hires/src.png"
    assert not any(n["class_type"].startswith(("KSampler", "CLIP", "Lora", "VAE")) for n in graph.values())
    assert wb.sampling_stages(graph) == []
    snap = wb.effective_snapshot({"workflow": graph, "hires": {"sourceImageId": 3}})
    assert snap["hires"]["scaleMode"] == "kandinsky" and not snap.get("steps")
    with pytest.raises(ValueError, match="Kandinsky"):
        wb.replay_workflow(graph, 0, "redo")
    with pytest.raises(ValueError, match="Kandinsky"):
        workflow.parse_workflow(graph)


def test_only_kandinsky_accepts_gallery_scale_above_two_and_keeps_cap():
    for mode in ("latent", "pixel", "seedvr2"):
        with pytest.raises(ValueError, match="倍率"):
            wb.hires_plan(1024, 576, 2.1, mode=mode)
    with pytest.raises(ValueError, match="倍率"):
        wb.hires_plan(800, 512, 4.1, mode="kandinsky")
    with pytest.raises(ValueError, match="4096"):
        wb.hires_plan(1025, 576, 4.0, mode="kandinsky")
    assert wb.hires_plan(1920, 1080, 1.5, mode="kandinsky")["outH"] == 1620
