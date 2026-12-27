"""Pinned upstream model files. Paths are relative to the ComfyUI installation."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Asset:
    name: str
    path: str
    url: str
    size: int
    sha256: str


_SEEDVR = "https://huggingface.co/Comfy-Org/SeedVR2/resolve/a31b4bb015e3c4c5e0f518cfbe071c808e3929ce"
_FLASH = ("https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-Flash"
          "/resolve/18fa6a871d88c80bc02c92cfe36e8d8eaf98bff6")
_GGUF = ("https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-Flash-GGUF"
         "/resolve/4c1adf1eac12d9a48734c28583c834aa9fb77a6d")


def _flash(name: str, size: int, sha256: str, *, repo: str = _FLASH) -> Asset:
    return Asset(name, f"models/kandinsky_sr/Flash-Q8/{name}", f"{repo}/{name}?download=true", size, sha256)


# SHA-256 is for the downloaded bytes, including for small Git-tracked JSON files.
CATALOG: dict[str, tuple[Asset, ...]] = {
    # Optional CPU analysis for the local detail pass. Only weights are downloaded;
    # neither the source image nor its prompt is part of the request.
    "localpaint": (
        Asset("selfie_multiclass_256x256.tflite", "models/detection/k2/selfie_multiclass_256x256.tflite",
              "https://storage.googleapis.com/mediapipe-models/image_segmenter/"
              "selfie_multiclass_256x256/float32/1/selfie_multiclass_256x256.tflite",
              16_371_837, "c6748b1253a99067ef71f7e26ca71096cd449baefa8f101900ea23016507e0e0"),
        Asset("face_landmarker.task", "models/detection/k2/face_landmarker.task",
              "https://storage.googleapis.com/mediapipe-models/face_landmarker/"
              "face_landmarker/float16/1/face_landmarker.task",
              3_758_596, "64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff"),
    ),
    "seedvr2": (
        Asset(
            "seedvr2_3b_int8_convrot.safetensors",
            "models/diffusion_models/seedvr2_3b_int8_convrot.safetensors",
            f"{_SEEDVR}/diffusion_models/seedvr2_3b_int8_convrot.safetensors?download=true",
            3_458_259_704,
            "c3dec8bcc5916843a8a858572970597462e1f2dc598d6dfd818f6cd40f53a157",
        ),
        Asset(
            "seedvr2_ema_vae_fp16.safetensors",
            "models/vae/seedvr2_ema_vae_fp16.safetensors",
            f"{_SEEDVR}/vae/seedvr2_ema_vae_fp16.safetensors?download=true",
            501_324_814,
            "20678548f420d98d26f11442d3528f8b8c94e57ee046ef93dbb7633da8612ca1",
        ),
    ),
    "kandinsky": (
        _flash("Kandinsky-ImageSR-2.0-Flash-Q8_0.gguf", 2_198_999_776,
               "44cc74a132d8f06a570b2ec6954d8542772bf0b54e9314bf576a871991af80b9", repo=_GGUF),
        _flash("model_index.json", 477,
               "30b0f0c5820935680b243b3b1e388cc57db06f2cfa2d41f091ebcb99b29bbab7"),
        _flash("transformer/config.json", 2_346,
               "4e42214c8fc8bf9e7f6a394a28148d3a375089e03c7c1810d1b72ee8713e1837"),
        _flash("vae/config.json", 824,
               "d37d708148a6d63f00080f2e9ab67904de8a52cb75b2601b1ca9dbd3674850a1"),
        _flash("vae/diffusion_pytorch_model.safetensors", 167_666_902,
               "f5b59a26851551b67ae1fe58d32e76486e1e812def4696a4bea97f16604d40a3"),
    ),
}
