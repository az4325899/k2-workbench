"""SeedVR2 still-image upscale using native ComfyUI nodes, no custom extension."""
from __future__ import annotations

import requests

MODEL = "seedvr2_3b_int8_convrot.safetensors"
VAE = "seedvr2_ema_vae_fp16.safetensors"
STEPS, CFG, SAMPLER, SCHEDULER = 1, 1.0, "euler", "simple"
COLORS = ("wavelet", "lab", "adain", "none")
DEFAULT_COLOR = "wavelet"
DEFAULT_STRENGTH = 100

_REQUIRED = {
    "SeedVR2Preprocess": {"resized_images"},
    "SeedVR2Conditioning": {"model", "vae_conditioning"},
    "SeedVR2PostProcessing": {"images", "original_resized_images", "color_correction_method"},
}


def color_settings(mode: str, strength: int) -> tuple[str, int]:
    if mode not in COLORS:
        raise ValueError("SeedVR2 校色方式须为 wavelet、lab、adain 或 none")
    if type(strength) is not int or not 0 <= strength <= 100:
        raise ValueError("SeedVR2 色彩保持强度须为 0–100 的整数")
    return mode, strength


def append_stage(add, pixels: list, width: int, height: int, seed: int, *, crop: bool = False,
                 color: str = DEFAULT_COLOR, strength: int = DEFAULT_STRENGTH) -> list:
    """One frame, one SeedVR2 pass. Reuse the exact resized image to remove VAE padding."""
    color, strength = color_settings(color, strength)
    width, height = int(width), int(height)
    if min(width, height) < 2 or width % 2 or height % 2:
        raise ValueError("SeedVR2 目标宽高必须为正偶数")
    reference = add("ImageScale", {
        "image": pixels, "width": width, "height": height, "upscale_method": "lanczos",
        "crop": "center" if crop else "disabled",
    })
    padded = add("SeedVR2Preprocess", {"resized_images": reference})
    vae = add("VAELoader", {"vae_name": VAE})
    model = add("UNETLoader", {"unet_name": MODEL, "weight_dtype": "default"})
    tile = {"tile_size": 512, "overlap": 128, "temporal_size": 64, "temporal_overlap": 8}
    latent = add("VAEEncodeTiled", {**tile, "pixels": padded, "vae": vae})
    positive = add("SeedVR2Conditioning", {"model": model, "vae_conditioning": latent})
    sampled = add("KSampler", {
        "model": model, "positive": positive, "negative": [positive[0], 1], "latent_image": latent,
        "seed": int(seed), "steps": STEPS, "cfg": CFG, "sampler_name": SAMPLER,
        "scheduler": SCHEDULER, "denoise": 1.0,
    })
    decoded = add("VAEDecodeTiled", {**tile, "samples": sampled, "vae": vae})
    def post(method: str):
        return add("SeedVR2PostProcessing", {
            "images": decoded, "original_resized_images": reference, "color_correction_method": method,
        })

    # Both branches reuse a single decoded super-resolution result. Do not dilute detail
    # with the Lanczos reference; it is used only for color, padding and alpha recovery.
    if not strength or color == "none":
        return post("none")
    if strength == 100:
        return post(color)
    return add("ImageBlend", {"image1": post("none"), "image2": post(color),
                              "blend_factor": strength / 100, "blend_mode": "normal"})


def _options(field):
    if not field:
        return ()
    if isinstance(field[0], list):
        return field[0]
    if len(field) > 1 and isinstance(field[1], dict):
        return field[1].get("options", ())
    return ()


def status(comfy_url: str) -> dict:
    """Only query the connected server. A stale local model cache cannot prove readiness."""
    result = {"ready": False, "model": MODEL, "vae": VAE, "missing": []}
    missing = result["missing"]
    try:
        with requests.Session() as session:
            session.trust_env = False  # Same direct connection as core.comfy.

            def inputs(name):
                response = session.get(f"{comfy_url.rstrip('/')}/object_info/{name}", timeout=3)
                if response.status_code == 404:
                    return {}
                response.raise_for_status()
                return response.json().get(name, {}).get("input", {}).get("required", {})

            for name, expected in _REQUIRED.items():
                if not expected.issubset(inputs(name)):
                    missing.append(name)
            for name, key, filename in (("UNETLoader", "unet_name", MODEL), ("VAELoader", "vae_name", VAE)):
                if filename not in _options(inputs(name).get(key)):
                    missing.append(filename)
    except (requests.RequestException, AttributeError, TypeError, ValueError, IndexError, KeyError):
        return {**result, "missing": ["ComfyUI"], "message": "无法读取 ComfyUI 的 SeedVR2 配置，请检查连接后重试"}
    if missing:
        return {**result, "message": "SeedVR2 缺少模型或兼容节点：" + "、".join(missing)}
    return {**result, "ready": True, "message": "SeedVR2 3B INT8 · 通用 VAE 已就绪"}


def check_graph(graph: dict, comfy_url: str) -> None:
    """Do not probe SeedVR2 on historical Krea-only tasks."""
    if not any(isinstance(n, dict) and n.get("class_type") == "SeedVR2Conditioning"
               for n in (graph or {}).values()):
        return
    info = status(comfy_url)
    if not info["ready"]:
        raise ValueError(info["message"])
    if any(isinstance(n, dict) and n.get("class_type") == "ImageBlend" for n in graph.values()):
        check_blend(comfy_url)


def check_blend(comfy_url: str) -> None:
    # No extra dependency for old jobs or for the 0% and 100% endpoints.
    try:
        with requests.Session() as session:
            session.trust_env = False
            r = session.get(f"{comfy_url.rstrip('/')}/object_info/ImageBlend", timeout=3)
            r.raise_for_status()
            args = r.json().get("ImageBlend", {}).get("input", {}).get("required", {})
    except (requests.RequestException, ValueError, AttributeError, TypeError) as exc:
        raise ValueError("无法读取 ComfyUI ImageBlend 节点，请检查连接") from exc
    if not {"image1", "image2", "blend_factor", "blend_mode"}.issubset(args or {}):
        raise ValueError("缺少 ImageBlend 节点，色彩保持强度请先选择 0% 或 100%")
