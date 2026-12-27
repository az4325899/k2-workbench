import pytest
import requests

import seedvr2


def test_status_queries_native_node_shapes_and_reports_missing(monkeypatch):
    fields = {
        "SeedVR2Preprocess": {"resized_images": ["IMAGE"]},
        "SeedVR2Conditioning": {"model": ["MODEL"], "vae_conditioning": ["LATENT"]},
        "SeedVR2PostProcessing": {"images": ["IMAGE"], "original_resized_images": ["IMAGE"],
                                  "color_correction_method": ["COMBO", {"options": ["none", "lab"]}]},
        "UNETLoader": {"unet_name": [[seedvr2.MODEL]]},
        "VAELoader": {"vae_name": ["COMBO", {"options": [seedvr2.VAE]}]},
    }
    url = "http://studio.invalid/"
    graph = {"1": {"class_type": "SeedVR2Conditioning"}}

    def fetch(session, address, timeout):
        assert not session.trust_env and timeout > 0 and address.startswith(url + "object_info/")
        name = address.rsplit("/", 1)[1]
        resp = requests.Response()
        resp.status_code = 200
        resp.json = lambda: {name: {"input": {"required": fields.get(name, {})}}}
        return resp

    monkeypatch.setattr(requests.Session, "get", fetch)
    assert seedvr2.status(url)["ready"]
    assert seedvr2.check_graph(graph, url) is None
    blend = {**graph, "2": {"class_type": "ImageBlend"}}
    with pytest.raises(ValueError, match="ImageBlend"):
        seedvr2.check_graph(blend, url)
    fields["ImageBlend"] = dict.fromkeys(("image1", "image2", "blend_factor", "blend_mode"))
    assert seedvr2.check_graph(blend, url) is None
    del fields["SeedVR2Preprocess"]
    fields["VAELoader"]["vae_name"] = [["qwen_image_vae.safetensors"]]
    info = seedvr2.status(url)
    assert not info["ready"] and set(info["missing"]) == {"SeedVR2Preprocess", seedvr2.VAE}
    with pytest.raises(ValueError, match="SeedVR2Preprocess"):
        seedvr2.check_graph(graph, url)


def test_offline_probe_does_not_interfere_with_old_jobs(monkeypatch):
    calls = []

    def unavailable(*args, **kwargs):
        calls.append(1)
        raise requests.Timeout()

    monkeypatch.setattr(requests.Session, "get", unavailable)
    seedvr2.check_graph({"1": {"class_type": "KSampler"}}, "http://studio.invalid")
    assert not calls
    info = seedvr2.status("http://studio.invalid")
    assert not info["ready"] and info["missing"] == ["ComfyUI"] and len(calls) == 1
    with pytest.raises(ValueError, match="ImageBlend"):
        seedvr2.check_blend("http://studio.invalid")
