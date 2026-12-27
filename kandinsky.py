"""Local still-image super-resolution, using the official Kandinsky ImageSR ComfyUI nodes."""
from __future__ import annotations

from pathlib import Path
import requests

# Relative to the ComfyUI working directory; never embed the user's absolute paths.
BUNDLE = "models/kandinsky_sr/Flash-Q8"
MODEL = "Kandinsky-ImageSR-2.0-Flash-Q8_0.gguf"
VAE = "vae/diffusion_pytorch_model.safetensors"
CREATIVITY = 4
_REQUIRED = {
    "LoadKandinskyImageSR": {"model", "transformer_weights", "compile_vae_decoder"},
    "KandinskyImageSRUpscale": {"imagesr_model", "image", "scale", "creativity"},
}


def append_stage(add, pixels: list, width: int, height: int, seed: int | None, *,
                 src_width: int, src_height: int, crop: bool = False) -> list:
    """ImageSR does not take noise or text. Match the requested canvas after its native pass."""
    width, height = int(width), int(height)
    if min(width, height, src_width, src_height) <= 0:
        raise ValueError("Kandinsky 放大尺寸无效")
    # Rounding a Krea latent to eight pixels should not turn 2x into a 4x pass.
    factor = 4 if width > 2 * src_width + 8 or height > 2 * src_height + 8 else 2
    loader = add("LoadKandinskyImageSR", {
        "model": BUNDLE, "transformer_weights": f"{BUNDLE}/{MODEL}",
        "compile_vae_decoder": False, "compile_vae_encoder": False, "compile_dit": False,
        "attention": "native", "accelerate": False, "taef1": False,
    })
    restored = add("KandinskyImageSRUpscale", {
        "imagesr_model": loader, "image": pixels, "scale": f"x{factor}", "creativity": CREATIVITY,
    })
    return add("ImageScale", {
        "image": restored, "width": width, "height": height, "upscale_method": "lanczos",
        "crop": "center" if crop else "disabled",
    })


def native_scale(graph: dict) -> int:
    for node in (graph or {}).values():
        if isinstance(node, dict) and node.get("class_type") == "KandinskyImageSRUpscale":
            return {"x1": 1, "x2": 2, "x4": 4}.get(node.get("inputs", {}).get("scale"), 0)
    return 0


def is_graph(graph: dict) -> bool:
    return any(isinstance(n, dict) and n.get("class_type") == "KandinskyImageSRUpscale"
               for n in (graph or {}).values())


def status(comfy_url: str) -> dict:
    result = {"ready": False, "model": MODEL, "vae": VAE, "missing": []}
    missing = result["missing"]
    from core import upscale_root
    root = Path(upscale_root()) / BUNDLE
    for name in (MODEL, "model_index.json", "transformer/config.json", "vae/config.json", VAE):
        if not (root / name).is_file():
            missing.append(name)
    try:
        with requests.Session() as session:
            session.trust_env = False
            for node, fields in _REQUIRED.items():
                response = session.get(f"{comfy_url.rstrip('/')}/object_info/{node}", timeout=3)
                if response.status_code == 404:
                    missing.append(node)
                    continue
                response.raise_for_status()
                args = response.json().get(node, {}).get("input", {})
                if not fields.issubset(args.get("required", {})):
                    missing.append(node)
    except (requests.RequestException, AttributeError, TypeError, ValueError):
        return {**result, "missing": ["ComfyUI"], "message": "无法读取 ComfyUI 的 Kandinsky 配置，请检查连接后重试"}
    if missing:
        return {**result, "message": "Kandinsky 缺少文件或兼容节点：" + "、".join(missing)}
    return {**result, "ready": True, "message": "Kandinsky ImageSR 2.0 Flash · 2B Q8 已就绪"}


def check_graph(graph: dict, comfy_url: str) -> None:
    if is_graph(graph):
        info = status(comfy_url)
        if not info["ready"]:
            raise ValueError(info["message"])
