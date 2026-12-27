# -*- coding: utf-8 -*-
"""工作流解析：从 ComfyUI API/UI 格式提取当前工作台支持的参数。

原则：沿节点连接关系识别模型链 / LoRA 链 / 采样阶段，不按数组顺序猜；
无法可靠识别的字段放进 unsupported，绝不猜。
"""
import json
import os

KS = ("KSampler", "KSamplerAdvanced")
LORA = ("LoraLoader", "LoraLoaderModelOnly")
UNET = ("UNETLoader", "UnetLoaderGGUF", "CheckpointLoaderSimple")
LATENT = ("EmptyLatentImage", "EmptySD3LatentImage")
CLIP = ("CLIPLoader", "CLIPLoaderGGUF")
TEXT = ("CLIPTextEncode", "TextEncodeQwenImage21", "TextEncodeQwenImage21GH",
        "TextEncodeQwenImageEditPlus")
WIDGETS = {
    "KSampler": ("seed", "steps", "cfg", "sampler_name", "scheduler", "denoise"),
    "KSamplerAdvanced": ("add_noise", "noise_seed", "steps", "cfg", "sampler_name", "scheduler",
                         "start_at_step", "end_at_step", "return_with_leftover_noise"),
    "UNETLoader": ("unet_name", "weight_dtype"), "UnetLoaderGGUF": ("unet_name",),
    "CheckpointLoaderSimple": ("ckpt_name",),
    "CLIPLoader": ("clip_name", "type", "device"), "CLIPLoaderGGUF": ("clip_name", "type"),
    "VAELoader": ("vae_name",),
    "LoraLoader": ("lora_name", "strength_model", "strength_clip"),
    "LoraLoaderModelOnly": ("lora_name", "strength_model"),
    "EmptyLatentImage": ("width", "height", "batch_size"),
    "EmptySD3LatentImage": ("width", "height", "batch_size"),
    "CLIPTextEncode": ("text",), "TextEncodeQwenImage21": ("text",),
    "TextEncodeQwenImage21GH": ("text",), "TextEncodeQwenImageEditPlus": ("prompt",),
    "ImageScaleBy": ("upscale_method", "scale_by"), "LatentUpscaleBy": ("upscale_method", "scale_by"),
    "ImageScale": ("upscale_method", "width", "height", "crop"),
    "SeedVR2PostProcessing": ("color_correction_method",),
    "ImageBlend": ("blend_factor", "blend_mode"),
    "KandinskyImageSRUpscale": ("scale", "creativity"),
    "LatentUpscale": ("upscale_method", "width", "height", "crop"),
}


def _widget_inputs(node):
    values = node.get("widgets_values")
    if isinstance(values, dict):
        return values
    keys = WIDGETS.get(node.get("type"), ())
    if not isinstance(values, list) or not keys:
        return {}
    if node.get("type") in KS:
        seed_control = 1 if node["type"] == "KSampler" else 2
        if len(values) > seed_control and values[seed_control] in ("fixed", "increment", "decrement", "randomize"):
            values = values[:seed_control] + values[seed_control + 1:]
    return dict(zip(keys, values))


def _flatten(nodes: list, links: list, prefix: str, definitions: dict, depth: int = 0) -> tuple[dict, dict]:
    """把一层 UI 节点/连线展开成 {id: 节点} 与 {link_id: [源节点, 槽位]}。

    子图（definitions.subgraphs）内的节点用 "实例id:" 前缀内联；跨子图边界的连线
    不还原（只影响提示词等外部输入），内部模型/采样/LoRA 链保持完整，参数仍可提取。
    """
    out, mapped = {}, {}
    for link in links or []:
        if isinstance(link, dict) and {"id", "origin_id", "origin_slot"} <= link.keys():
            mapped[link["id"]] = [prefix + str(link["origin_id"]), link["origin_slot"]]
        elif isinstance(link, (list, tuple)) and len(link) >= 5:
            mapped[link[0]] = [prefix + str(link[1]), link[2]]
    for node in nodes or []:
        if not isinstance(node, dict) or not node.get("type"):
            continue
        sub = definitions.get(node["type"]) if depth < 4 else None
        if sub:
            inner, inner_links = _flatten(sub.get("nodes"), sub.get("links"),
                                          prefix + str(node["id"]) + ":", definitions, depth + 1)
            out.update(inner)
            mapped.update(inner_links)
            continue
        inputs = _widget_inputs(node).copy()
        for item in node.get("inputs") or []:
            if not isinstance(item, dict) or not item.get("name"):
                continue
            if item.get("link") in mapped:
                inputs[item["name"]] = mapped[item["link"]]
            elif "widget" in item:          # 部分导出器把常量放在 inputs[].widget
                inputs.setdefault(item["name"], item["widget"])
            elif "default" in item:
                inputs.setdefault(item["name"], item["default"])
        out[prefix + str(node["id"])] = {"class_type": node["type"], "inputs": inputs,
                                         "mode": node.get("mode", 0)}
    return out, mapped


def _norm(wf):
    """统一成 {id: {class_type, inputs}}（兼容 API 格式与 UI 格式）。"""
    if isinstance(wf, dict) and "nodes" in wf and isinstance(wf["nodes"], list):
        definitions = {sg.get("id"): sg for sg in ((wf.get("definitions") or {}).get("subgraphs") or [])
                       if isinstance(sg, dict) and sg.get("id")}
        nodes, _links = _flatten(wf["nodes"], wf.get("links"), "", definitions)
        return nodes
    if isinstance(wf, dict) and "prompt" in wf and isinstance(wf["prompt"], dict):
        wf = wf["prompt"]
    if isinstance(wf, dict):
        return {str(k): {"class_type": v.get("class_type"), "inputs": v.get("inputs") or {}}
                for k, v in wf.items() if isinstance(v, dict)}
    raise ValueError("无法识别的工作流格式")


def _link(v):
    """返回 (node_id, slot) 或 None。"""
    if isinstance(v, (list, tuple)) and len(v) == 2 and isinstance(v[0], (str, int)):
        return str(v[0]), v[1]
    return None


def _upstream(nodes, start, classes, depth=0, seen=None):
    """沿 model 输入向上找指定类型的节点。"""
    seen = seen or set()
    cur = nodes.get(str(start))
    while cur and depth < 40:
        if cur.get("class_type") in classes:
            return str(start), cur
        nxt = _link(cur.get("inputs", {}).get("model"))
        if not nxt or nxt[0] in seen:
            return None, None
        seen.add(nxt[0])
        start, cur = nxt[0], nodes.get(nxt[0])
        depth += 1
    return None, None


def _chain_loras(nodes, sampler_id):
    """从 sampler 的 model 输入向上收集 LoRA，返回按挂载顺序（自底向上）。"""
    out = []
    nid = sampler_id
    cur = nodes.get(nid)
    guard = 0
    while cur and guard < 40:
        m = _link(cur.get("inputs", {}).get("model"))
        if not m:
            break
        node = nodes.get(m[0])
        if not node:
            break
        if node.get("class_type") in LORA and node.get("mode", 0) not in (2, 4):
            ins = node.get("inputs", {})
            out.append({
                "node": m[0],
                "name": ins.get("lora_name"),
                "weight": ins.get("strength_model", ins.get("strength")),
                "clipWeight": ins.get("strength_clip", 0),
            })
        nid, cur = m[0], node
        guard += 1
    return list(reversed(out))


def _find(nodes, cls):
    return [(k, v) for k, v in nodes.items() if v.get("class_type") == cls and v.get("mode", 0) not in (2, 4)]


def _linked_node(nodes, node, field):
    link = _link(node.get("inputs", {}).get(field))
    src = nodes.get(link[0], {}) if link else {}
    return src if src.get("mode", 0) not in (2, 4) else {}


def _seedvr_color(nodes, sampler=None):
    """只沿实际保存的分支反查校色，不能把混合节点的未校色输入当成最终结果。"""
    for _, save in _find(nodes, "SaveImage") or _find(nodes, "PreviewImage"):
        post = _linked_node(nodes, save, "images")
        strength = 100
        if post.get("class_type") == "ImageBlend":
            blend = post["inputs"]
            factor = blend.get("blend_factor")
            if (blend.get("blend_mode") != "normal" or type(factor) not in (int, float)
                    or not 0 <= factor <= 1):
                continue
            raw = _linked_node(nodes, post, "image1")
            post = _linked_node(nodes, post, "image2")
            if (raw.get("class_type") != "SeedVR2PostProcessing"
                    or raw["inputs"].get("color_correction_method") != "none"
                    or any(raw["inputs"].get(k) != post.get("inputs", {}).get(k)
                           for k in ("images", "original_resized_images"))):
                continue
            strength = round(factor * 100)
        if post.get("class_type") != "SeedVR2PostProcessing":
            continue
        decoded = _linked_node(nodes, post, "images")
        if sampler is not None and _linked_node(nodes, decoded, "samples") is not sampler:
            continue
        color = post["inputs"].get("color_correction_method")
        if color in ("wavelet", "lab", "adain", "none"):
            return {"seedvrColor": color, "seedvrStrength": strength}
    return {}


def seedvr_settings(wf: dict) -> dict:
    """读取主图或独立放大图的校色设置；旧版仅有 none 节点，不套用新版默认值。"""
    return _seedvr_color(_norm(wf))


def _restore_targets(nodes, seedvr, base):
    """跟踪同一首采分支，区分 SeedVR2 的预缩放和 Kandinsky 的最终输出尺寸。"""
    for sampler in seedvr.values():
        encoded = _linked_node(nodes, sampler, "latent_image")
        prep = _linked_node(nodes, encoded, "pixels")
        scale = _linked_node(nodes, prep, "resized_images")
        decoded = _linked_node(nodes, scale, "image")
        if scale.get("class_type") == "ImageScale" and _linked_node(nodes, decoded, "samples") is base:
            yield "seedvr2", scale["inputs"], _seedvr_color(nodes, sampler)
    for _, scale in _find(nodes, "ImageScale"):
        sr = _linked_node(nodes, scale, "image")
        if sr.get("class_type") != "KandinskyImageSRUpscale":
            continue
        decoded = _linked_node(nodes, sr, "image")
        if _linked_node(nodes, decoded, "samples") is base:
            yield "kandinsky", scale["inputs"], {}


def parse_workflow(wf: dict, known: dict | None = None) -> dict:
    """返回 {params, loras, stage2, unsupported, warnings, prompt, seed}。"""
    known = known or {}
    nodes = _norm(wf)
    warnings, unsupported = [], []

    samplers = _find(nodes, "KSampler")
    advanced = _find(nodes, "KSamplerAdvanced")
    seedvr = {sid: node for sid, node in samplers + advanced
              if _linked_node(nodes, node, "negative").get("class_type") == "SeedVR2Conditioning"}
    samplers = [(sid, n) for sid, n in samplers if sid not in seedvr]
    advanced = [(sid, n) for sid, n in advanced if sid not in seedvr]
    supported = set(WIDGETS) | {"ConditioningZeroOut", "VAEDecode", "SaveImage", "PreviewImage",
                               "LoadKandinskyImageSR",
                               "SeedVR2Conditioning", "SeedVR2Preprocess", "SeedVR2PostProcessing", "VAEEncodeTiled",
                               "VAEDecodeTiled", "ModelSamplingAuraFlow", "Note", "MarkdownNote"}
    unsupported_nodes = sorted({v["class_type"] for v in nodes.values()
                                if isinstance(v.get("class_type"), str) and v["class_type"] not in supported})
    if unsupported_nodes:
        warnings.append("存在未识别的节点：" + "、".join(unsupported_nodes[:8]))

    if not samplers and not advanced:
        if seedvr:
            raise ValueError("这是独立的 SeedVR2 放大工作流，没有可导入的首采模型，请从画廊使用二采放大")
        if _find(nodes, "KandinskyImageSRUpscale"):
            raise ValueError("这是独立的 Kandinsky 放大工作流，没有可导入的首采模型，请从画廊使用二采放大")
        raise ValueError("工作流里没有 KSampler / KSamplerAdvanced")

    # 基础阶段：谁吃 EmptyLatentImage 就是第一阶段；否则取普通 KSampler
    def first_stage(cands):
        for sid, n in cands:
            lk = _link(n.get("inputs", {}).get("latent_image"))
            if lk and nodes.get(lk[0], {}).get("class_type") in LATENT:
                return sid, n
        return None

    base_id, base = first_stage(samplers) or first_stage(advanced) or (samplers[0] if samplers else advanced[0])
    bi = base.get("inputs", {})
    params = {
        "steps": bi.get("steps"), "cfg": bi.get("cfg"),
        "sampler": bi.get("sampler_name"), "scheduler": bi.get("scheduler"),
        "denoise": bi.get("denoise"),
        "seed": bi.get("seed", bi.get("noise_seed")),
    }
    if not isinstance(params["seed"], int):
        warnings.append("Seed 为随机/动态输入，未记录实际值")
        params["seed"] = None

    # 模型链
    _, mnode = _upstream(nodes, base_id, UNET)
    if mnode:
        cls = mnode.get("class_type")
        if cls != "CheckpointLoaderSimple":
            params["unet"] = mnode["inputs"].get("unet_name")
        else:
            params["unet"] = mnode["inputs"].get("ckpt_name")
    else:
        unsupported.append("unet")

    # LoRA 链
    loras = _chain_loras(nodes, base_id)
    for l in loras:
        if not l.get("name"):
            warnings.append("LoRA 节点缺少文件名，已跳过")
    loras = [l for l in loras if l.get("name")]

    # CLIP / VAE
    clips = [item for cls in CLIP for item in _find(nodes, cls)]
    if clips:
        params["clip"] = clips[0][1]["inputs"].get("clip_name") or clips[0][1]["inputs"].get("clip_name1")
        params["clipType"] = clips[0][1]["inputs"].get("type") or params.get("clipType")
    vas = _find(nodes, "VAELoader")
    if seedvr:
        # 两套 VAE 同时存在；导入时不能把放大模型的 VAE 当作首采 VAE。
        for decoder in _find(nodes, "VAEDecode") + _find(nodes, "VAEDecodeTiled"):
            if _linked_node(nodes, decoder[1], "samples") is base:
                vae = _linked_node(nodes, decoder[1], "vae")
                if vae.get("class_type") == "VAELoader":
                    params["vae"] = vae["inputs"].get("vae_name")
                    break
    elif vas:
        params["vae"] = vas[0][1]["inputs"].get("vae_name")

    # 尺寸
    source = _link(bi.get("latent_image"))
    lat = nodes.get(source[0], {}) if source else {}
    if lat.get("class_type") in LATENT:
        params["bw"] = lat["inputs"].get("width")
        params["bh"] = lat["inputs"].get("height")
    else:
        unsupported.append("size")

    # 提示词（沿 positive/negative 找 CLIPTextEncode 的文本）
    def text_of(v, depth=0):
        """沿 conditioning 链向上找 CLIPTextEncode（穿过 ZeroOut / SetArea 等中转节点）。"""
        lk = _link(v)
        if not lk or depth > 8:
            return None
        node = nodes.get(lk[0])
        if not node:
            return None
        ins = node.get("inputs", {})
        if node.get("class_type") in TEXT:
            t = ins.get("text")
            return t if isinstance(t, str) else None
        for key in ("conditioning", "conditioning_1", "conditioning_to", "positive", "negative"):
            if key in ins:
                got = text_of(ins[key], depth + 1)
                if got is not None:
                    return got
        return None

    pos = text_of(bi.get("positive"))
    neg = text_of(bi.get("negative"))
    if pos is None and bi.get("positive") and not _link(bi.get("positive")):
        unsupported.append("prompt")

    # 二阶段
    stage2 = None
    for sid, sn in advanced:
        ins = sn.get("inputs", {})
        if sid == base_id:
            continue
        if ins.get("add_noise") == "enable" and _link(ins.get("latent_image")) and                 nodes.get(_link(ins["latent_image"])[0], {}).get("class_type") in ("EmptyLatentImage", "EmptySD3LatentImage"):
            continue          # 这才是第一阶段
        stage2 = {
            "upSteps": ins.get("steps"), "upCfg": ins.get("cfg"),
            "upSampler": ins.get("sampler_name"), "upScheduler": ins.get("scheduler"),
            "upDen": ins.get("denoise"), "startAt": ins.get("start_at_step"),
        }
        break
    if stage2 is None:
        for sid, sn in samplers:
            if sid == base_id:
                continue
            ins = sn.get("inputs", {})
            stage2 = {"upSteps": ins.get("steps"), "upCfg": ins.get("cfg"),
                      "upSampler": ins.get("sampler_name"), "upScheduler": ins.get("scheduler"),
                      "upDen": ins.get("denoise")}
            break

    # 放大倍率：ImageScaleBy / LatentUpscaleBy。这是「二阶段放大倍数」= 工作台的 up，
    # 不是基图倍率 pxScale（两者含义不同，混用会导致尺寸与清晰度都对不上）
    params["up"] = 1.0
    for cls in ("ImageScaleBy", "LatentUpscaleBy", "LatentUpscale"):
        hits = _find(nodes, cls)
        if hits:
            ins = hits[0][1]["inputs"]
            scale = ins.get("scale_by") or ins.get("scale")
            try:
                params["up"] = round(float(scale), 4)
                params["upscaleMethod"] = ins.get("upscale_method") or ins.get("method") or ""
            except Exception:
                pass
            break

    for engine, scale, settings in _restore_targets(nodes, seedvr, base):
        dims = (params.get("bw"), params.get("bh"), scale.get("width"), scale.get("height"))
        if not all(type(n) is int and n > 0 for n in dims):
            unsupported.append("图片放大目标尺寸")
            break
        bw, bh, fw, fh = dims
        params.update(upMode=engine, up=round(max(fw / bw, fh / bh), 4),
                      outW=fw, outH=fh, upscaleMethod=scale.get("upscale_method"))
        params.update(settings)
        stage2 = {"upMode": engine}  # 不能覆盖旧的 latent 重绘参数。
        break

    # 兼容性检查
    miss = []
    if params.get("unet") and known.get("unet") and params["unet"] not in known["unet"]:
        miss.append(params["unet"])
    for l in loras:
        if known.get("loras") and l["name"] not in known["loras"]:
            miss.append(l["name"])
    if params.get("sampler") and known.get("samplers") and params["sampler"] not in known["samplers"]:
        warnings.append(f"采样器 {params['sampler']} 不在当前 ComfyUI 列表")
    if params.get("scheduler") and known.get("schedulers") and params["scheduler"] not in known["schedulers"]:
        warnings.append(f"调度器 {params['scheduler']} 不在当前 ComfyUI 列表")

    return {"params": params, "loras": loras, "stage2": stage2,
            "prompt": {"positive": pos, "negative": neg},
            "missing": miss, "unsupported": unsupported, "warnings": warnings,
            "node_count": len(nodes)}


def list_workflows(dirs) -> list[dict]:
    out = []
    for d in dirs:
        if not d or not os.path.isdir(d):
            continue
        for base, _dirs, files in os.walk(d):
            for f in files:
                if not f.lower().endswith(".json"):
                    continue
                p = os.path.join(base, f)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                out.append({"name": os.path.splitext(f)[0], "file": f, "path": p,
                            "size": st.st_size, "mtime": int(st.st_mtime),
                            "dir": os.path.basename(d)})
    out.sort(key=lambda x: -x["mtime"])
    return out[:300]
