# -*- coding: utf-8 -*-
"""本机路径：ComfyUI 与输出目录都可用环境变量覆盖，便于在别的机器上跑。"""
import os

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(HERE)


def _detect_comfy() -> str:
    env = os.environ.get("COMFY_DIR")
    if env:
        return env
    for p in (r"E:/ai/ComfyUI", os.path.join(WS, "ComfyUI"),
              os.path.expanduser("~/ComfyUI"), r"C:/ComfyUI"):
        if os.path.isfile(os.path.join(p, "main.py")):
            return p
    return r"E:/ai/ComfyUI"


COMFY_ROOT = _detect_comfy()
LORA_DIR = os.environ.get("STUDIO_LORA_DIR") or os.path.join(COMFY_ROOT, "models", "loras")
