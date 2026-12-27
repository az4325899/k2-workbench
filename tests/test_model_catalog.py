"""Offline checks for the upscaler and local region detection assets."""
import re
import sys
from dataclasses import FrozenInstanceError
from pathlib import Path
from urllib.parse import urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kandinsky
import seedvr2
from model_catalog import Asset, CATALOG


def test_catalog_matches_runtime_layout_without_basename_collisions():
    assert set(CATALOG) == {"seedvr2", "kandinsky", "localpaint"}
    assert {a.name: a.path for a in CATALOG["seedvr2"]} == {
        seedvr2.MODEL: f"models/diffusion_models/{seedvr2.MODEL}",
        seedvr2.VAE: f"models/vae/{seedvr2.VAE}",
    }
    flash = (kandinsky.MODEL, "model_index.json", "transformer/config.json", "vae/config.json", kandinsky.VAE)
    assert {a.name: a.path for a in CATALOG["kandinsky"]} == {name: f"{kandinsky.BUNDLE}/{name}" for name in flash}
    files = [a for group in CATALOG.values() for a in group]
    assert len(files) == len({a.path.casefold() for a in files}) == 9
    assert len({a.name.casefold() for a in files}) == 9


def test_paint_assets_allow_exact_versioned_urls_only():
    from model_fetch import _official
    assert sum(a.size for a in CATALOG["localpaint"]) == 20_130_433
    for asset in CATALOG["localpaint"]:
        assert asset.url.startswith("https://storage.googleapis.com/mediapipe-models/")
        assert asset.url.endswith("/1/" + asset.name)
        assert asset.path == "models/detection/k2/" + asset.name
        assert re.fullmatch("[a-f0-9]{64}", asset.sha256)
        _official(asset.url, initial=True)
        for other in (asset.url + "?x=1", asset.url.replace("/1/", "/2/"), asset.url.replace("https:", "http:")):
            with pytest.raises(ValueError):
                _official(other, initial=True)
        with pytest.raises(ValueError):
            _official(asset.url, initial=False)


@pytest.mark.parametrize("mode,total", [("seedvr2", 3_959_584_518), ("kandinsky", 2_366_670_325)])
def test_only_immutable_pinned_official_assets(mode, total):
    files = CATALOG[mode]
    assert isinstance(files, tuple) and sum(a.size for a in files) == total
    for a in files:
        assert isinstance(a, Asset) and type(a.size) is int and a.size > 0
        assert re.fullmatch("[a-f0-9]{64}", a.sha256)
        assert re.fullmatch(r"models/[a-zA-Z0-9_./-]+", a.path) and ".." not in a.path
        if mode == "seedvr2":
            repo, remote = "Comfy-Org/SeedVR2", a.path.removeprefix("models/")
        else:
            repo = "kandinskylab/Kandinsky-ImageSR-2.0-Flash" + ("-GGUF" if a.name == kandinsky.MODEL else "")
            remote = a.name
        parsed = urlsplit(a.url)
        assert (parsed.scheme, parsed.netloc, parsed.query, parsed.fragment) == (
            "https", "huggingface.co", "download=true", "")
        assert re.fullmatch("/" + re.escape(repo) + "/resolve/[a-f0-9]{40}/" + re.escape(remote), parsed.path)
    with pytest.raises(FrozenInstanceError):
        files[0].url = "invalid"
