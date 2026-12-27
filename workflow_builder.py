# -*- coding: utf-8 -*-
"""工作流构建与二阶段/多轮采样规划。

纯函数：只依赖传入的快照与尺寸，不读写数据库，方便单测与复用。
"""
import math
import re
from copy import deepcopy

import kandinsky
import seedvr2
from workflow import seedvr_settings


_SR_MODES = ("seedvr2", "kandinsky")


def _restore_image(mode, add, pixels, width, height, seed, *, src_width, src_height,
                   seedvr_color, seedvr_strength, crop=False):
    """独立图片放大仅接收像素，不沿用首采的 LoRA 和文本条件。"""
    if mode == "kandinsky":
        return kandinsky.append_stage(add, pixels, width, height, seed, crop=crop,
                                      src_width=src_width, src_height=src_height)
    return seedvr2.append_stage(add, pixels, width, height, seed, crop=crop,
                                color=seedvr_color, strength=seedvr_strength)


def sampling_stages(graph: dict) -> list[dict]:
    """从冻结工作流读取采样参数和实际条件连接，兼容旧快照。"""
    stages = []
    if not isinstance(graph, dict):
        return stages
    # Studio 以递增 ID 建立各采样阶段。导出文件可能按字符串排序（13 在 7 前）。
    for key in sorted(graph, key=lambda k: int(k) if str(k).isdigit() else math.inf):
        node = graph[key]
        if not isinstance(node, dict) or node.get("class_type") not in ("KSampler", "KSamplerAdvanced"):
            continue
        data = node.get("inputs")
        if not isinstance(data, dict):
            continue
        link = data.get("negative")
        neg = graph.get(str(link[0])) if isinstance(link, list) and link else None
        kind = neg.get("class_type") if isinstance(neg, dict) else None
        stages.append({
            "node": key, "seed": data.get("seed", data.get("noise_seed")),
            "steps": data.get("steps"), "cfg": data.get("cfg"), "denoise": data.get("denoise"),
            "sampler": data.get("sampler_name"), "scheduler": data.get("scheduler"),
            "negativeMode": {"CLIPTextEncode": "text", "ConditioningZeroOut": "zero"}.get(kind, "unknown"),
        })
        if kind == "SeedVR2Conditioning":
            stages[-1].update(engine="seedvr2", negativeMode="seedvr2")
    return stages


def effective_snapshot(snapshot: dict) -> dict:
    """校正旧派生图的参数摘要，不写回历史数据。每个快照只保留当前操作。"""
    if not isinstance(snapshot, dict):
        return {}
    graph = snapshot.get("workflow") or {}
    derived = [k for k in ("hires", "inpaint", "refine", "img2img")
               if isinstance(snapshot.get(k), dict) and snapshot[k]]
    if snapshot.get("upMode") == "seedvr2" and isinstance(graph, dict) and (
            "seedvrColor" not in snapshot or "seedvrStrength" not in snapshot):
        snapshot = {**seedvr_settings(graph), **snapshot}
    if not derived or not isinstance(graph, dict):
        return snapshot
    # 早期快照会继承上一步的 hires/inpaint/refine 标记，实际载入路径标明本轮操作。
    paths = [str(n["inputs"].get("image", "")) for n in graph.values()
             if isinstance(n, dict) and n.get("class_type") == "LoadImage" and isinstance(n.get("inputs"), dict)]
    current = next((k for k in derived if any(p.startswith(f"studio_{k}/") for p in paths)), derived[-1])
    result = {k: v for k, v in snapshot.items() if k not in derived}
    meta = dict(snapshot[current])
    stages = sampling_stages(graph)
    if not stages and current == "hires" and kandinsky.is_graph(graph):
        meta["scaleMode"] = "kandinsky"
    if stages:
        params = {k: stages[0][k] for k in ("cfg", "sampler", "scheduler", "steps", "denoise", "seed")
                  if stages[0].get(k) is not None}
        result.update(params)
        meta.update(params)
        if current == "img2img" and "denoise" in params:
            meta["strength"] = params["denoise"]
        if current == "hires":
            # 旧版本只在 hires 内保存实际参数，顶层和 up* 仍然是源图的值。
            for field, value in (("upSteps", "steps"), ("upCfg", "cfg"), ("upDen", "denoise"),
                                 ("upSampler", "sampler"), ("upScheduler", "scheduler")):
                if value in params:
                    result[field] = params[value]
            if stages[0].get("engine") == "seedvr2":
                meta["scaleMode"] = "seedvr2"
                for key, value in seedvr_settings(graph).items():
                    meta.setdefault(key, result.get(key, value))
                    result.setdefault(key, meta[key])
            meta.setdefault("scaleMode", "latent" if any(
                isinstance(n, dict) and n.get("class_type") == "LatentUpscale" for n in graph.values()) else "pixel")
    result[current] = meta
    return result


def _attach_loras(graph, model, clip, loras):
    """在模型和 CLIP 两条链上按顺序挂载，模型专用节点不截断 CLIP。"""
    nid = 30
    for item in loras:
        while str(nid) in graph:
            nid += 1
        sid = str(nid)
        cw = float(item.get("clipWeight") or 0)
        inputs = {"model": model, "lora_name": item["name"], "strength_model": float(item["weight"])}
        if cw:
            inputs.update(clip=clip, strength_clip=cw)
            clip = [sid, 1]
        graph[sid] = {"class_type": "LoraLoader" if cw else "LoraLoaderModelOnly", "inputs": inputs}
        model = [sid, 0]
    return model, clip


def replay_workflow(source: dict, seed: int, prefix: str, loras: list[dict] | None = None) -> dict:
    """重放已冻结的 Studio 图。保留逐阶段 Seed 偏移和全部图像、遮罩及缩放节点。"""
    graph = deepcopy(source)
    stages = sampling_stages(graph)
    saves = [n["inputs"] for n in graph.values() if n.get("class_type") == "SaveImage"]
    if not stages and kandinsky.is_graph(graph):
        raise ValueError("Kandinsky 图片放大不使用采样种子和 LoRA，请从源作品重新发起放大")
    if not stages or not saves or any(type(s["seed"]) is not int for s in stages):
        raise ValueError("缺少可重放的采样或保存节点")
    delta = seed - stages[0]["seed"]
    for stage in stages:
        sampler = graph[stage["node"]]
        field = "seed" if sampler["class_type"] == "KSampler" else "noise_seed"
        sampler["inputs"][field] = stage["seed"] + delta
    for save in saves:
        save["filename_prefix"] = prefix
    if loras is not None:
        # 只在明确改变挂载时改线；保留原条件节点与遮罩路径。
        samplers = [graph[s["node"]]["inputs"] for s in stages if s.get("engine") != "seedvr2"]
        if not samplers:
            if loras:
                raise ValueError("SeedVR2 后置放大不加载 LoRA，请从源作品调整")
            return graph
        encoders = [n["inputs"] for n in graph.values() if n["class_type"] == "CLIPTextEncode"]
        old = {key for key, node in graph.items() if node["class_type"] in ("LoraLoader", "LoraLoaderModelOnly")}

        def root(nodes, field):
            if not nodes or any(n.get(field) != nodes[0].get(field) for n in nodes):
                raise ValueError("该工作流包含多条模型或 CLIP 链，无法安全调整 LoRA")
            link = nodes[0].get(field)
            seen = set()
            while isinstance(link, list) and link and link[0] in old:
                if link[0] in seen:
                    raise ValueError("LoRA 节点存在循环引用")
                seen.add(link[0])
                link = graph[link[0]]["inputs"].get(field)
            if not isinstance(link, list) or len(link) != 2 or link[0] not in graph:
                raise ValueError("原模型或 CLIP 链缺失")
            return link

        model, clip = root(samplers, "model"), root(encoders, "clip")
        for key in old:
            del graph[key]
        model, clip = _attach_loras(graph, model, clip, loras)
        for sampler in samplers:
            sampler["model"] = model
        for encoder in encoders:
            encoder["clip"] = clip
    return graph


def _text_negative(cfg, disabled):
    return not disabled and float(cfg or 0) > 1.01


def extreme_canvas(snap: dict, w: int, h: int, fw: int, fh: int) -> tuple[int, int] | None:
    """Krea 2 超长画幅的首采尺寸。按正常比例首采时返回 None。"""
    if snap.get("initImage") or isinstance(snap.get("img2img"), dict) or snap.get("clipType", "krea2") != "krea2":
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
    mode = str(snap.get("upMode") or "latent").lower()
    direct = mode == "direct"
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
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": neg}} if _text_negative(snap.get("cfg"), snap.get("disableNeg"))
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
    mo, co = _attach_loras(g, ["1", 0], ["2", 0], loras)
    g["4"]["inputs"]["clip"] = co
    if g["5"]["class_type"] == "CLIPTextEncode":
        g["5"]["inputs"]["clip"] = co
    g["7"]["inputs"]["model"] = mo

    nid = max(60, 30 + len(loras))

    def add(cls: str, inputs: dict):
        nonlocal nid
        sid = str(nid)
        nid += 1
        g[sid] = {"class_type": cls, "inputs": inputs}
        return [sid, 0]

    img = snap.get("img2img")
    if isinstance(img, dict):
        # 全图图生图只替换首采起点。不可沿用续采样路径的放大、裁切或额外重绘。
        digest = img.get("sha256")
        if (not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or img.get("input") != f"studio_img2img/{digest}.png"):
            raise ValueError("图生图输入文件名与快照摘要不符")
        source = img.get("fromW"), img.get("fromH")
        if (any(type(n) is not int or n <= 0 for n in (*source, fw, fh))
                or fw % 16 or fh % 16 or (img.get("w"), img.get("h")) != (fw, fh)):
            raise ValueError("图生图尺寸无效，目标宽高须与快照一致并对齐至 16 像素")
        strength = img.get("strength")
        if type(strength) not in (int, float) or not 0 < strength <= 1:
            raise ValueError("图生图重绘强度须大于 0 且不超过 1")
        pixels = add("LoadImage", {"image": img["input"]})
        if source != (fw, fh):
            pixels = add("ImageScale", {"image": pixels, "width": fw, "height": fh,
                                        "upscale_method": "lanczos", "crop": "disabled"})
        del g["6"]
        g["7"]["inputs"].update(latent_image=add("VAEEncode", {"pixels": pixels, "vae": ["3", 0]}),
                                 denoise=float(strength))
        return g

    up = 0.0 if direct else float(snap.get("up") or 1)
    plan = pass_plan(snap)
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
    if mode in _SR_MODES:
        # 使用实际首采画布：超长画幅可能已调整，不能用最终目标倒推输入尺寸。
        g["9"]["inputs"]["images"] = _restore_image(
            mode, add, head, fw, fh, seed + 11, src_width=lw, src_height=lh, crop=bool(canvas),
            seedvr_color=snap.get("seedvrColor", seedvr2.DEFAULT_COLOR),
            seedvr_strength=snap.get("seedvrStrength", seedvr2.DEFAULT_STRENGTH))
        return g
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
        up_cfg = float(snap.get("upCfg", snap.get("cfg", 1.0)))
        up_neg = ["5", 0]
        if _text_negative(up_cfg, snap.get("disableNeg")) != (g["5"]["class_type"] == "CLIPTextEncode"):
            up_neg = (add("CLIPTextEncode", {"clip": co, "text": neg}) if up_cfg > 1.01
                      else add("ConditioningZeroOut", {"conditioning": ["4", 0]}))
        g["13"] = {"class_type": "KSampler", "inputs": {
            "model": mo, "positive": ["4", 0], "negative": up_neg, "latent_image": ["12", 0],
            "seed": seed + 11, "steps": int(snap.get("upSteps", 8)),
            "cfg": up_cfg,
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


def _base_recipe(source: dict):
    """派生重绘只拿首采模型和对应的 VAE；冻结图节点顺序不保证与执行顺序一致。"""
    stages = sampling_stages(source)
    base = next((s["node"] for s in stages if s.get("engine") != "seedvr2"
                 and source[s["node"]]["class_type"] == "KSampler"), None)
    if base is None and any(s.get("engine") == "seedvr2" for s in stages):
        raise ValueError("SeedVR2 后置放大不包含原始模型链，请从源作品发起重绘")
    if base is None and kandinsky.is_graph(source):
        raise ValueError("Kandinsky 后置放大不包含原始模型链，请从源作品发起重绘")
    sampler = source.get(base, {}).get("inputs")
    decoders = [n["inputs"] for n in source.values() if n.get("class_type") in ("VAEDecode", "VAEDecodeTiled")]
    decoder = next((d for d in decoders if d.get("samples") == [base, 0]), decoders[0] if decoders else None)
    if not sampler or not decoder or not {"model", "positive", "negative"} <= sampler.keys() or "vae" not in decoder:
        raise ValueError("原作品缺少可复用的采样或 VAE 节点")
    return sampler, decoder["vae"]


def build_refine_workflow(source: dict, image: str | None, seed: int, width: int, height: int,
                          steps: int, denoise: float, prefix: str) -> dict:
    """复用作品工作流实际的模型、LoRA 与条件链。

    image 有值 → 以原图为起点放大重绘（img2img）；image 为 None → 同参数在该尺寸重新出图（txt2img）。
    """
    sampler, vae = _base_recipe(source)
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


def inpaint_plan(bbox: tuple[int, int, int, int], width: int, height: int,
                 mode: str = "auto", edge: int = 1024) -> dict:
    """局部重绘的裁剪框与采样尺寸。bbox=(left, top, right, bottom)，像素坐标。

    auto：外接框外扩 35%（至少 96px）并对齐 16，等比放大到长边 edge（最多 2 倍）；
    full：整张图参与采样，长边缩到 edge 以内。
    """
    left, top, right, bottom = [int(v) for v in bbox]
    left, top = max(0, left), max(0, top)
    right, bottom = min(width, right), min(height, bottom)
    if width < 64 or height < 64:
        raise ValueError("源图尺寸过小，无法局部重绘")
    if right <= left or bottom <= top:
        raise ValueError("遮罩范围无效")
    edge = max(512, min(2048, int(edge)))
    if mode == "full":
        x0, y0, cw, ch = 0, 0, width, height
        scale = min(1.0, edge / max(cw, ch))
    elif mode == "auto":
        pad = max(96, round(max(right - left, bottom - top) * 0.35))
        x0 = max(0, ((left - pad) // 16) * 16)
        y0 = max(0, ((top - pad) // 16) * 16)
        x1 = min(width, -(-(right + pad) // 16) * 16)
        y1 = min(height, -(-(bottom + pad) // 16) * 16)
        cw, ch = min(width - x0, max(64, x1 - x0)), min(height - y0, max(64, y1 - y0))
        scale = min(edge / max(cw, ch), 2.0)
    else:
        raise ValueError("不支持的局部重绘模式")

    def align(value: float) -> int:
        return max(64, int(round(value / 8.0)) * 8)

    sw, sh = align(cw * scale), align(ch * scale)
    if max(sw, sh) > 4096:
        raise ValueError("局部重绘采样尺寸超出上限")
    return {"x": x0, "y": y0, "w": cw, "h": ch, "sw": sw, "sh": sh,
            "mode": mode, "edge": edge, "scale": round(sw / cw, 5)}


def _clip_link(source: dict, link, depth: int = 0):
    """沿条件链向上找到 CLIPTextEncode 的 clip 输入，用于替换提示词文本。"""
    if depth > 10 or not (isinstance(link, list) and len(link) == 2 and link[0] in source):
        return None
    node = source[link[0]]
    if node.get("class_type") == "CLIPTextEncode":
        clip = node.get("inputs", {}).get("clip")
        if isinstance(clip, list) and len(clip) == 2:
            return clip
    for value in node.get("inputs", {}).values():
        if isinstance(value, list) and len(value) == 2 and isinstance(value[0], str) and value[0] in source:
            found = _clip_link(source, value, depth + 1)
            if found:
                return found
    return None


def _stage_negative(source, sampler, add, cfg, text, disabled):
    """只有目标阶段的条件模式改变时才重接，优先复用原 CLIP（包含 LoRA）。"""
    link = sampler["negative"]
    if text is None and not disabled:
        return link
    current = source[link[0]]
    if not _text_negative(cfg, disabled):
        if current["class_type"] == "ConditioningZeroOut":
            return link
        return add("ConditioningZeroOut", {"conditioning": sampler["positive"]})
    if current["class_type"] == "CLIPTextEncode" and current["inputs"].get("text") == text:
        return link
    clip = _clip_link(source, link) or _clip_link(source, sampler["positive"])
    if not clip:
        raise ValueError("原作品缺少 CLIP 文本编码节点，无法连接反向提示词")
    return add("CLIPTextEncode", {"clip": clip, "text": text})


def build_inpaint_workflow(source: dict, image: str, mask: str, plan: dict,
                           seed: int, steps: int, denoise: float,
                           cfg: float | None, prefix: str,
                           prompt_text: str | None = None, negative_text: str | None = None,
                           *, inherited_negative: str | None = None, disable_negative: bool = False) -> dict:
    """涂抹局部重绘：裁剪放大 → 遮罩约束采样 → 解码回缩 → 按遮罩回贴原图。

    image / mask 为 ComfyUI input 下的相对路径；plan 来自 inpaint_plan()。
    原图未涂抹区域由 ImageCompositeMasked 用原像素回贴，保证不经过 VAE 往返。
    prompt_text / negative_text 为 None 时沿用原作品条件链；给了文本则用原 CLIP 输入新建文本编码。
    """
    sampler, vae = _base_recipe(source)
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

    positive_link, negative_link = sampler["positive"], sampler["negative"]
    if prompt_text is not None:
        clip = _clip_link(source, sampler["positive"]) or _clip_link(source, sampler["negative"])
        if not clip:
            raise ValueError("原作品缺少 CLIP 文本编码节点，无法替换提示词")
        positive_link = add("CLIPTextEncode", {"text": prompt_text, "clip": clip})
    if negative_text == "" and not disable_negative:
        # 兼容显式清空反向文本的请求：用空文本编码，不能再接回原图的负面词。
        clip = _clip_link(source, sampler["negative"]) or _clip_link(source, sampler["positive"])
        if not clip:
            raise ValueError("原作品缺少 CLIP 文本编码节点，无法替换反向提示词")
        negative_link = add("CLIPTextEncode", {"text": negative_text, "clip": clip})
    elif negative_text is not None or cfg is not None or disable_negative:
        actual_cfg = cfg if cfg is not None else sampler.get("cfg")
        negative_link = _stage_negative(source, sampler, add, actual_cfg,
                                        negative_text if negative_text is not None else inherited_negative,
                                        disable_negative)

    x0, y0, cw, ch = int(plan["x"]), int(plan["y"]), int(plan["w"]), int(plan["h"])
    sw, sh = int(plan["sw"]), int(plan["sh"])
    if x0 % 8 or y0 % 8:
        raise ValueError("局部裁剪原点未对齐到 8 像素")
    if min(cw, ch, sw, sh) < 64 or max(sw, sh) > 4096:
        raise ValueError("局部重绘尺寸超出范围")
    scale = {"upscale_method": "bicubic", "crop": "disabled"}
    tile = {"tile_size": 512, "overlap": 64, "temporal_size": 64, "temporal_overlap": 8}
    original = add("LoadImage", {"image": image})
    crop = add("ImageCrop", {"image": original, "width": cw, "height": ch, "x": x0, "y": y0})
    pixels = crop if (sw, sh) == (cw, ch) else add("ImageScale", {**scale, "image": crop, "width": sw, "height": sh})
    latent = add("VAEEncode", {"pixels": pixels, "vae": vae})
    mask_raw = add("LoadImageMask", {"image": mask, "channel": "red"})
    mask_image = add("MaskToImage", {"mask": mask_raw})
    mask_crop = add("ImageCrop", {"image": mask_image, "width": cw, "height": ch, "x": x0, "y": y0})
    mask_pixels = add("ImageToMask", {"image": mask_crop, "channel": "red"})
    masked = add("SetLatentNoiseMask", {"samples": latent, "mask": mask_pixels})
    sampler_in = {**sampler, "positive": positive_link, "negative": negative_link,
                  "latent_image": masked, "seed": seed, "steps": steps, "denoise": denoise}
    if cfg is not None:
        sampler_in["cfg"] = cfg
    ks = add("KSampler", sampler_in)
    decoded = add("VAEDecodeTiled", {**tile, "samples": ks, "vae": vae})
    if (sw, sh) != (cw, ch):
        decoded = add("ImageScale", {**scale, "image": decoded, "width": cw, "height": ch})
    merged = add("ImageCompositeMasked", {"destination": original, "source": decoded, "x": x0, "y": y0,
                                          "resize_source": False, "mask": mask_pixels})
    add("SaveImage", {"images": merged, "filename_prefix": prefix})
    return graph


def hires_safe_size(width: int, height: int, max_edge: int = 2880,
                    max_area: int = 3_800_000) -> dict | None:
    """超过安全分辨率时，先在该尺寸重采样，再用 Lanczos 放大到目标（干净但细节略软）。"""
    width, height = int(width), int(height)
    if width < 64 or height < 64:
        raise ValueError("目标尺寸无效")
    scale = min(1.0, max_edge / max(width, height), math.sqrt(max_area / (width * height)))
    if scale >= 0.999:
        return None
    sw = max(64, int(width * scale) // 8 * 8)
    sh = max(64, int(height * scale) // 8 * 8)
    return {"w": sw, "h": sh, "scale": round(scale, 4)}


HIRES_AI_MAX = 16384


def _tile_layout(w: int, h: int, mode: str, scale: float) -> dict:
    """坐标统一用成品像素表示；整行裁剪与分块均落在模型输入网格上。"""
    from hires_tiles import boxes
    factor = 4 if mode == "kandinsky" and scale > 2 and not (w % 4 or h % 4) else 2
    side = 1536 if mode == "seedvr2" else 2048
    overlap = 160 if mode == "seedvr2" else 192

    def fit(n):
        # 均匀分摊最后一块的空余，避免只多出几个像素时重复计算整块。
        count = max(1, math.ceil((n - overlap) / (side - overlap)))
        span = min(n, math.ceil((n + overlap * (count - 1)) / (count * 32)) * 32)
        # Kandinsky Flash 的 VAE 在 1792 以内沿该轴最多二分，1792 恰好
        # 分成两个 1024。增至 1824 时改为三个 784，降低单次编解码峰值。
        # 只为本地精绘调整外块上下文；不改画布、模型、倍率或旧任务快照。
        if mode == "localpaint" and max(w, h) <= 8192 and n >= 1824 and 1760 <= span <= 1792:
            return 1824
        return span

    layout = dict(width=w, height=h, tileW=fit(w), tileH=fit(h), overlap=overlap, factor=factor)
    rects = boxes(layout)
    cols = sum(y == 0 for _, y, _, _ in rects)
    layout.update(cols=cols, rows=len(rects) // cols, count=len(rects))
    return layout


def hires_plan(width: int, height: int, scale: float = 1.35, rounds: int = 1,
               mode: str = "latent", up_max: int = 4096, *, long_edge: int | None = None) -> dict:
    """后置二采尺寸规划：传统重绘对齐 8 像素，独立图片放大只需要偶数目标。"""
    width, height = int(width), int(height)
    ai = mode in _SR_MODES or mode == "localpaint"
    ceiling = HIRES_AI_MAX if ai else 4096
    if width < 64 or height < 64 or max(width, height) > ceiling:
        raise ValueError(f"源图尺寸超出放大范围（64–{ceiling}）")
    if mode == "localpaint" and max(width, height) > 8192:
        raise ValueError("原画级精绘请使用长边不超过 8192 px 的原图")
    limit = 4.0 if mode in ("kandinsky", "localpaint") else 2.0
    if long_edge is not None:
        if not ai or long_edge not in (4096, 8192, 15360, 16384):
            raise ValueError("仅 AI 图片放大支持指定长边 4096、8192、15360、16384")
        if long_edge <= max(width, height):
            raise ValueError("指定长边必须大于原图长边")
        scale = long_edge / max(width, height)
        up_max = ceiling
    elif not (1.05 <= float(scale) <= limit):
        raise ValueError(f"每轮放大倍率需在 1.05–{limit} 之间")
    rounds = int(rounds)
    if rounds not in (1, 2):
        raise ValueError("后置二采轮次只支持 1–2 轮")
    if mode not in ("latent", "pixel") and not ai:
        raise ValueError("不支持的放大模式")
    if ai:
        rounds = 1
    up_max = max(2048, min(ceiling, int(up_max)))
    targets, w, h = [], width, height
    for _ in range(rounds):
        if ai:
            nw, nh = (round(n * float(scale) / 2) * 2 for n in (w, h))
        else:
            nw = max(64, int(round(w * float(scale) / 8.0)) * 8)
            nh = max(64, int(round(nw * h / float(w) / 8.0)) * 8)
        if max(nw, nh) > up_max:
            raise ValueError(f"放大后长边 {max(nw, nh)}px 超过上限 {up_max}px："
                             f"调小倍率或轮次")
        targets.append({"w": nw, "h": nh})
        w, h = nw, nh
    result = {"scale": round(float(scale), 3), "rounds": rounds, "mode": mode,
              "width": width, "height": height, "targets": targets,
              "outW": w, "outH": h, "upMax": up_max}
    if mode == "localpaint" and max(w, h) > 2048:
        result["tileLayout"] = _tile_layout(w, h, mode, 2)
    elif ai and max(w, h) > 4096:
        result["tileLayout"] = _tile_layout(w, h, mode, float(scale))
    return result


def build_hires_workflow(source: dict, image: str, plan: dict, seed: int | None,
                         denoise: float | None, denoise2: float | None, steps: int | None,
                         cfg: float | None, prefix: str,
                         sampler: str | None = None, scheduler: str | None = None,
                         final_w: int | None = None, final_h: int | None = None,
                         *, negative_text: str | None = None, disable_negative: bool = False,
                         seedvr_color: str = seedvr2.DEFAULT_COLOR,
                         seedvr_strength: int = seedvr2.DEFAULT_STRENGTH,
                         prepared: tuple[dict, list] | None = None) -> dict:
    """后置二采：从成品图单次独立放大，或复用原模型链逐轮重采样。

    image 为 ComfyUI input 下的相对路径；plan 来自 hires_plan()。
    每轮 VAEEncodeTiled → 放大 → KSampler → VAEDecodeTiled，第二轮的起点是第一轮的解码结果。
    """
    if not plan.get("targets"):
        raise ValueError("后置二采缺少目标尺寸")
    graph = dict(prepared[0]) if prepared else {}

    def add(node, inputs):
        key = str(len(graph) + 1000)
        while key in graph:
            key = str(int(key) + 1)
        graph[key] = {"class_type": node, "inputs": inputs}
        return [key, 0]

    if plan.get("mode") in _SR_MODES:
        target = plan["targets"][-1]
        pixels = prepared[1] if prepared else add("LoadImage", {"image": image})
        layout = plan.get("tileLayout")
        if layout:
            from hires_tiles import boxes
            # 一行一个输出节点，避免在合成阶段把整张 16K 图和权重图同时塞入显存。
            # 先统一定位采样网格，再等比例切块；末块左/上回贴与 CPU 羽化端完全一致。
            factor = layout["factor"]
            tw, th = layout["tileW"], layout["tileH"]
            iw, ih = layout["width"] // factor, layout["height"] // factor
            if (iw, ih) != (plan["width"], plan["height"]):
                pixels = add("ImageScale", {"image": pixels, "upscale_method": "lanczos",
                                            "crop": "disabled", "width": iw, "height": ih})
            for row, (_, top, _, _) in enumerate(boxes(layout)[::layout["cols"]]):
                strip = add("ImageCrop", {"image": pixels, "width": iw, "height": th // factor,
                                          "x": 0, "y": top // factor})
                tiles = add("SplitImageToTileList", {"image": strip, "tile_width": max(64, tw // factor),
                            "tile_height": max(64, th // factor), "overlap": layout["overlap"] // factor})
                result = _restore_image(plan["mode"], add, tiles, tw, th, seed,
                                        src_width=tw // factor, src_height=th // factor,
                                        seedvr_color=seedvr_color, seedvr_strength=seedvr_strength)
                add("SaveImage", {"images": result, "filename_prefix": f"{prefix}_row{row:02d}"})
            return graph
        output = _restore_image(plan["mode"], add, pixels, int(final_w or target["w"]), int(final_h or target["h"]),
                                seed, src_width=plan["width"], src_height=plan["height"],
                                seedvr_color=seedvr_color, seedvr_strength=seedvr_strength)
        add("SaveImage", {"images": output, "filename_prefix": prefix})
        return graph

    sampler_in, vae = _base_recipe(source)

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

    for link in (sampler_in["model"], sampler_in["positive"], sampler_in["negative"], vae):
        keep(link)
    if any(not isinstance(link, list) or not link or link[0] not in graph
           for link in (sampler_in["model"], sampler_in["positive"], sampler_in["negative"], vae)):
        raise ValueError("原作品的模型或提示词条件链不完整")

    negative = _stage_negative(source, sampler_in, add, cfg if cfg is not None else sampler_in.get("cfg"),
                               negative_text, disable_negative)
    tile = {"tile_size": 512, "overlap": 64, "temporal_size": 64, "temporal_overlap": 8}
    pixels = add("LoadImage", {"image": image})
    for i, target in enumerate(plan["targets"]):
        tw, th = int(target["w"]), int(target["h"])
        if plan.get("mode") == "pixel":
            scaled = add("ImageScale", {"image": pixels, "upscale_method": "lanczos",
                                        "width": tw, "height": th, "crop": "disabled"})
            latent = add("VAEEncodeTiled", {**tile, "pixels": scaled, "vae": vae})
        else:
            latent = add("VAEEncodeTiled", {**tile, "pixels": pixels, "vae": vae})
            latent = add("LatentUpscale", {"samples": latent, "upscale_method": "bislerp",
                                           "width": tw, "height": th, "crop": "disabled"})
        inputs = {**sampler_in, "negative": negative, "latent_image": latent, "seed": seed + i * 17,
                  "steps": int(steps), "denoise": float(denoise if i == 0 else denoise2)}
        if cfg is not None:
            inputs["cfg"] = float(cfg)
        if sampler:
            inputs["sampler_name"] = sampler
        if scheduler:
            inputs["scheduler"] = scheduler
        ks = add("KSampler", inputs)
        pixels = add("VAEDecodeTiled", {**tile, "samples": ks, "vae": vae})
    if final_w and final_h and (int(final_w), int(final_h)) != (
            int(plan["targets"][-1]["w"]), int(plan["targets"][-1]["h"])):
        pixels = add("ImageScale", {"image": pixels, "upscale_method": "lanczos",
                                    "width": int(final_w), "height": int(final_h), "crop": "disabled"})
    add("SaveImage", {"images": pixels, "filename_prefix": prefix})
    return graph


MIN_UP_STEPS = 4        # 二阶段最少步数：1–3 步会把 LatentUpscale 的伪影固化（实测网格纹）

def validate_upscale(s: dict) -> list[str]:
    """二阶参数体检：返回问题列表（空=通过）。不静默改值。"""
    errs = []
    if str(s.get("upMode") or "").lower() in _SR_MODES:
        return errs  # 专用单步恢复模型，不受 latent 重绘步数与 denoise 下限约束。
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
    mode = str(s.get("upMode") or "latent").lower()
    try:
        total = int(s.get("upPasses") or 2)
    except Exception:
        total = 2
    total = 1 if mode == "direct" else 2 if mode in _SR_MODES else max(2, min(4, total))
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
