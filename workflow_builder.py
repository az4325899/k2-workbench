# -*- coding: utf-8 -*-
"""工作流构建与二阶段/多轮采样规划。

纯函数：只依赖传入的快照与尺寸，不读写数据库，方便单测与复用。
"""


def extreme_canvas(snap: dict, w: int, h: int, fw: int, fh: int) -> tuple[int, int] | None:
    """Krea 2 超长画幅的首采尺寸。按正常比例首采时返回 None。"""
    if snap.get("initImage") or snap.get("clipType", "krea2") != "krea2":
        return None
    if max(w, h) < 3 * min(w, h) and max(fw, fh) < 3 * min(fw, fh):
        return None
    # 限制长边，以约 4:9 构图，后续再居中取景到目标比例。
    long_edge = min(1152, max(w, h))
    short_edge = max(16, round(long_edge * (4 / 9) / 16) * 16)
    return (short_edge, long_edge) if w < h else (long_edge, short_edge)


def build_workflow(snap: dict, prompt: str, neg: str, seed: int, w: int, h: int,
                   fw: int, fh: int, loras: list[dict], prefix: str) -> dict:
    unet = snap.get("unet")
    is_gguf = str(unet).lower().endswith(".gguf")
    direct = str(snap.get("upMode") or "latent").lower() == "direct"
    lw, lh = (fw, fh) if direct else (w, h)
    canvas = extreme_canvas(snap, lw, lh, fw, fh)
    lw, lh = canvas or (lw, lh)
    init_name = str(snap.get("initImage") or "")
    g = {
        "1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": unet}} if is_gguf
        else {"class_type": "UNETLoader", "inputs": {"unet_name": unet, "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": snap.get("clip"), "type": snap.get("clipType", "krea2"), "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": snap.get("vae")}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": neg}} if float(snap.get("cfg") or 1) > 1.01 and not snap.get("disableNeg")
        else {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["4", 0]}},
        "6": {"class_type": "EmptyLatentImage", "inputs": {"width": lw, "height": lh, "batch_size": 1}},
        "7": {"class_type": "KSampler", "inputs": {
            "model": ["1", 0], "positive": ["4", 0], "negative": ["5", 0], "latent_image": ["6", 0],
            "seed": seed, "steps": int(snap.get("steps", 8)), "cfg": float(snap.get("cfg", 1.0)),
            "sampler_name": snap.get("sampler", "euler"),
            "scheduler": snap.get("scheduler", "simple"),
            "denoise": float(snap.get("denoise", 1.0))}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["3", 0]}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": prefix}},
    }
    mo, co, n = ["1", 0], ["2", 0], 30
    for l in loras:
        sid = str(n)
        n += 1
        cw = float(l.get("clipWeight") or 0)
        if cw != 0:          # 非零（含负值）都要走 LoraLoader，负权重是合法调节手段
            g[sid] = {"class_type": "LoraLoader", "inputs": {"model": mo, "clip": co, "lora_name": l["name"],
                                                             "strength_model": float(l["weight"]),
                                                             "strength_clip": cw}}
            mo, co = [sid, 0], [sid, 1]
        else:
            g[sid] = {"class_type": "LoraLoaderModelOnly", "inputs": {"model": mo, "lora_name": l["name"],
                                                                      "strength_model": float(l["weight"])}}
            mo = [sid, 0]
    g["4"]["inputs"]["clip"] = co
    if g["5"]["class_type"] == "CLIPTextEncode":
        g["5"]["inputs"]["clip"] = co
    g["7"]["inputs"]["model"] = mo

    up = 0.0 if direct else float(snap.get("up") or 1)
    plan = pass_plan(snap)
    nid = 60

    def add(cls: str, inputs: dict):
        nonlocal nid
        sid = str(nid)
        nid += 1
        g[sid] = {"class_type": cls, "inputs": inputs}
        return [sid, 0]

    if init_name:
        # 图生图续采样：从已有图片开始，每轮「latent 放大 + 重采样」直到目标轮次
        pixels = add("LoadImage", {"image": init_name})
        for i in range(max(1, plan["extra"] or 1)):
            latent = add("VAEEncode", {"pixels": pixels, "vae": ["3", 0]})
            latent = add("LatentUpscaleBy", {"samples": latent, "upscale_method": "nearest-exact",
                                             "scale_by": plan["factor"]})
            ks = add("KSampler", {
                "model": mo, "positive": ["4", 0], "negative": ["5", 0], "latent_image": latent,
                "seed": seed + i * 17, "steps": plan["steps"],
                "cfg": float(snap.get("cfg", 1.0)),
                "sampler_name": snap.get("upSampler") or snap.get("sampler", "euler"),
                "scheduler": snap.get("upScheduler") or snap.get("scheduler", "simple"),
                "denoise": plan["denoise"]})
            pixels = add("VAEDecodeTiled", {"samples": ks, "vae": ["3", 0], "tile_size": 512,
                                            "overlap": 64, "temporal_size": 64, "temporal_overlap": 8})
        # 续采样不经过文生图起点，去掉空白 latent 与首轮采样，避免留下无用节点
        for dead in ("6", "7", "8"):
            g.pop(dead, None)
        g["9"]["inputs"]["images"] = pixels
        return g

    head = ["8", 0]
    if up > 1:
        manual_size = (int(snap.get("outW") or 0) >= 64 and int(snap.get("outH") or 0) >= 64)
        if canvas or manual_size or snap.get("importOutputEdge") or snap.get("importNativeEdge"):
            g["12"] = {"class_type": "LatentUpscale", "inputs": {
                "samples": ["7", 0], "upscale_method": "nearest-exact",
                "width": fw, "height": fh, "crop": "center" if canvas else "disabled"}}
        else:
            g["12"] = {"class_type": "LatentUpscaleBy", "inputs": {
                "samples": ["7", 0], "upscale_method": "nearest-exact",
                "scale_by": max(fw / max(w, 1), fh / max(h, 1))}}
        g["13"] = {"class_type": "KSampler", "inputs": {
            "model": mo, "positive": ["4", 0], "negative": ["5", 0], "latent_image": ["12", 0],
            "seed": seed + 11, "steps": int(snap.get("upSteps", 8)),
            "cfg": float(snap.get("upCfg", snap.get("cfg", 1.0))),
            "sampler_name": snap.get("upSampler") or snap.get("sampler", "euler"),
            "scheduler": snap.get("upScheduler") or snap.get("scheduler", "simple"),
            "denoise": float(snap.get("upDen", 0.42))}}
        g["14"] = {"class_type": "VAEDecodeTiled", "inputs": {"samples": ["13", 0], "vae": ["3", 0],
                                                             "tile_size": 512, "overlap": 64,
                                                             "temporal_size": 64, "temporal_overlap": 8}}
        head = ["14", 0]
    elif canvas:
        head = add("ImageScale", {"image": head, "upscale_method": "bicubic",
                                  "width": fw, "height": fh, "crop": "center"})
    for i in range(plan["extra"]):
        latent = add("VAEEncode", {"pixels": head, "vae": ["3", 0]})
        latent = add("LatentUpscaleBy", {"samples": latent, "upscale_method": "nearest-exact",
                                        "scale_by": plan["factor"]})
        ks = add("KSampler", {
            "model": mo, "positive": ["4", 0], "negative": ["5", 0], "latent_image": latent,
            "seed": seed + 31 + i * 17, "steps": plan["steps"],
            "cfg": float(snap.get("cfg", 1.0)),
            "sampler_name": snap.get("upSampler") or snap.get("sampler", "euler"),
            "scheduler": snap.get("upScheduler") or snap.get("scheduler", "simple"),
            "denoise": plan["denoise"]})
        head = add("VAEDecodeTiled", {"samples": ks, "vae": ["3", 0], "tile_size": 512, "overlap": 64,
                                     "temporal_size": 64, "temporal_overlap": 8})
    g["9"]["inputs"]["images"] = head
    return g

def build_refine_workflow(source: dict, image: str | None, seed: int, width: int, height: int,
                          steps: int, denoise: float, prefix: str) -> dict:
    """复用作品工作流实际的模型、LoRA 与条件链。

    image 有值 → 以原图为起点放大重绘（img2img）；image 为 None → 同参数在该尺寸重新出图（txt2img）。
    """
    sampler = next((node["inputs"] for node in source.values() if node.get("class_type") == "KSampler"), None)
    decoder = next((node["inputs"] for node in source.values()
                    if node.get("class_type") in ("VAEDecode", "VAEDecodeTiled")), None)
    if not sampler or not decoder or not {"model", "positive", "negative"} <= sampler.keys() or "vae" not in decoder:
        raise ValueError("原作品缺少可复用的采样或 VAE 节点")
    graph = {}

    def keep(value):
        if not (isinstance(value, list) and len(value) == 2 and isinstance(value[0], str)
                and isinstance(value[1], int) and value[0] in source):
            return
        node_id = value[0]
        if node_id in graph:
            return
        node = source[node_id]
        graph[node_id] = node
        for item in node.get("inputs", {}).values():
            keep(item)

    vae = decoder["vae"]
    for link in (sampler["model"], sampler["positive"], sampler["negative"], vae):
        keep(link)
    if any(not isinstance(link, list) or not link or link[0] not in graph
           for link in (sampler["model"], sampler["positive"], sampler["negative"], vae)):
        raise ValueError("原作品的模型或提示词条件链不完整")

    def add(node, inputs):
        key = str(len(graph) + 1000)
        while key in graph:
            key = str(int(key) + 1)
        graph[key] = {"class_type": node, "inputs": inputs}
        return [key, 0]

    sample_w, sample_h = (max(8, round(n / 8) * 8) for n in (width, height))
    scale = {"upscale_method": "bicubic", "crop": "disabled"}
    tile = {"tile_size": 512, "overlap": 64, "temporal_size": 64, "temporal_overlap": 8}
    if image:
        pixels = add("LoadImage", {"image": image})
        pixels = add("ImageScale", {**scale, "image": pixels, "width": sample_w, "height": sample_h})
        latent = add("VAEEncodeTiled", {**tile, "pixels": pixels, "vae": vae})
    else:
        # 从零生成：与工作台常规出图一致，空 latent 起步，原图只提供画幅
        latent = add("EmptyLatentImage", {"width": sample_w, "height": sample_h, "batch_size": 1})
    latent = add("KSampler", {**sampler, "latent_image": latent, "seed": seed, "steps": steps, "denoise": denoise})
    pixels = add("VAEDecodeTiled", {**tile, "samples": latent, "vae": vae})
    if (sample_w, sample_h) != (width, height):
        pixels = add("ImageScale", {**scale, "image": pixels, "width": width, "height": height})
    add("SaveImage", {"images": pixels, "filename_prefix": prefix})
    return graph


MIN_UP_STEPS = 4        # 二阶段最少步数：1–3 步会把 LatentUpscale 的伪影固化（实测网格纹）

def validate_upscale(s: dict) -> list[str]:
    """二阶参数体检：返回问题列表（空=通过）。不静默改值。"""
    errs = []
    try:
        up = float(s.get("up") or 1)
        us = int(s.get("upSteps") or 0)
    except Exception:
        return errs
    if up > 1.001 and us < MIN_UP_STEPS and str(s.get("upMode") or "latent").lower() != "direct":
        errs.append(f"二阶段放大 ×{up} 但步数只有 {us}（最少 {MIN_UP_STEPS}）："
                    f"1–3 步会在放大后留下网格纹与涂抹，请在「二段」里把步数调到 8")
    if up > 1.001:
        try:
            den = float(s.get("upDen") or 0)
        except Exception:
            den = 0
        if den <= 0.05:
            errs.append(f"二阶段 denoise={den} 过低，放大后几乎没有重绘，会保留放大插值的糊感")
    return errs

def pass_plan(s: dict) -> dict:
    """追加采样规划：总轮次 2–4 → 额外轮次 0–2，并给出每轮倍数与重绘参数。

    direct（单阶段直出）只做一次采样：无论遗留的 upPasses 是多少，都不追加放大轮次。
    """
    direct = str(s.get("upMode") or "latent").lower() == "direct"
    try:
        total = int(s.get("upPasses") or 2)
    except Exception:
        total = 2
    total = 1 if direct else max(2, min(4, total))
    try:
        factor = float(s.get("upPassFactor") or 1.35)
    except Exception:
        factor = 1.35
    factor = min(2.0, max(1.05, factor))
    try:
        denoise = float(s.get("upPassDenoise") if s.get("upPassDenoise") is not None else 0.3)
    except Exception:
        denoise = 0.3
    denoise = min(0.9, max(0.05, denoise))
    try:
        steps = int(s.get("upPassSteps") or 8)
    except Exception:
        steps = 8
    return {"total": total, "extra": max(0, total - 2), "factor": factor,
            "denoise": denoise, "steps": max(MIN_UP_STEPS, min(40, steps))}

def pass_final_size(s: dict, w: int, h: int) -> tuple[int, int]:
    """把追加轮次算进最终尺寸（8 对齐），超过长边上限则拒绝而不是悄悄缩水。"""
    plan = pass_plan(s)
    if not plan["extra"]:
        return w, h
    fw = round(w * plan["factor"] ** plan["extra"])
    fh = round(h * plan["factor"] ** plan["extra"])
    fw, fh = max(8, round(fw / 8) * 8), max(8, round(fh / 8) * 8)
    try:
        cap = int(s.get("upPassMax") or 4096)
    except Exception:
        cap = 4096
    if max(fw, fh) > cap:
        raise ValueError(f"追加 {plan['extra']} 轮后长边 {max(fw, fh)}px 超过上限 {cap}px："
                         f"调小每轮倍数或轮次，或在设置里提高上限")
    return fw, fh
