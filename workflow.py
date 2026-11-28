# -*- coding: utf-8 -*-
"""工作流解析：从 ComfyUI API/UI 格式提取当前工作台支持的参数。

原则：沿节点连接关系识别模型链 / LoRA 链 / 采样阶段，不按数组顺序猜；
无法可靠识别的字段放进 unsupported，绝不猜。
"""
import json
import os

KS = ("KSampler", "KSamplerAdvanced")
LORA = ("LoraLoader", "LoraLoaderModelOnly")


def _norm(wf):
    """统一成 {id: {class_type, inputs}}（兼容 API 格式与 UI 格式）。"""
    if isinstance(wf, dict) and "nodes" in wf and isinstance(wf["nodes"], list):
        nodes = {}
        for n in wf["nodes"]:
            nid = str(n.get("id"))
            nodes[nid] = {"class_type": n.get("type"), "inputs": {}, "_ui": n, "_links": n.get("inputs") or []}
        # UI 格式：用 links 表还原输入连线
        links = {}
        for l in wf.get("links") or []:
            if isinstance(l, (list, tuple)) and len(l) >= 5:
                links[l[0]] = (str(l[1]), l[2])       # link_id -> (origin_node, origin_slot)
        for nid, n in nodes.items():
            for inp in n["_ui"].get("inputs") or []:
                if inp.get("link") is not None and inp["link"] in links:
                    src, slot = links[inp["link"]]
                    n["inputs"][inp["name"]] = [src, slot]
                else:
                    n["inputs"][inp["name"]] = inp.get("widget") if "widget" in inp else inp.get("default")
            for k, v in (n["_ui"].get("widgets_values") or {}).items() if isinstance(n["_ui"].get("widgets_values"), dict) else []:
                n["inputs"][k] = v
            wv = n["_ui"].get("widgets_values")
            if isinstance(wv, list):
                n["_widgets"] = wv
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
        if node.get("class_type") in LORA:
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
    return [(k, v) for k, v in nodes.items() if v.get("class_type") == cls]


def parse_workflow(wf: dict, known: dict | None = None) -> dict:
    """返回 {params, loras, stage2, unsupported, warnings, prompt, seed}。"""
    known = known or {}
    nodes = _norm(wf)
    warnings, unsupported = [], []

    samplers = _find(nodes, "KSampler")
    advanced = _find(nodes, "KSamplerAdvanced")
    unsupported_nodes = sorted({v.get("class_type") for v in nodes.values()
                                if v.get("class_type") not in
                                set(KS) | set(LORA) | {
                                    "UNETLoader", "CLIPLoader", "VAELoader", "CheckpointLoaderSimple",
                                    "EmptyLatentImage", "CLIPTextEncode", "ConditioningZeroOut",
                                    "ImageScaleBy", "LatentUpscale", "LatentUpscaleBy", "VAEDecode",
                                    "SaveImage", "PreviewImage", "VAEDecodeTiled", "ModelSamplingAuraFlow"}})
    if unsupported_nodes:
        warnings.append("存在未识别的节点：" + "、".join(unsupported_nodes[:8]))

    if not samplers and not advanced:
        raise ValueError("工作流里没有 KSampler / KSamplerAdvanced")

    # 基础阶段：谁吃 EmptyLatentImage 就是第一阶段；否则取普通 KSampler
    def first_stage(cands):
        for sid, n in cands:
            lk = _link(n.get("inputs", {}).get("latent_image"))
            if lk and nodes.get(lk[0], {}).get("class_type") in ("EmptyLatentImage", "EmptySD3LatentImage"):
                return sid, n
        return None, None

    base_id, base = first_stage(samplers) or first_stage(advanced) or (samplers[0] if samplers else advanced[0])
    bi = base.get("inputs", {})
    params = {
        "steps": bi.get("steps"), "cfg": bi.get("cfg"),
        "sampler": bi.get("sampler_name"), "scheduler": bi.get("scheduler"),
        "denoise": bi.get("denoise"),
        "seed": bi.get("seed") or bi.get("noise_seed"),
    }
    if not isinstance(params["seed"], int):
        warnings.append("Seed 为随机/动态输入，未记录实际值")
        params["seed"] = None

    # 模型链
    mid, mnode = _upstream(nodes, base_id, {"UNETLoader", "CheckpointLoaderSimple"})
    if mnode:
        cls = mnode.get("class_type")
        if cls == "UNETLoader":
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
    clips = _find(nodes, "CLIPLoader")
    if clips:
        params["clip"] = clips[0][1]["inputs"].get("clip_name") or clips[0][1]["inputs"].get("clip_name1")
        params["clipType"] = clips[0][1]["inputs"].get("type") or params.get("clipType")
    vas = _find(nodes, "VAELoader")
    if vas:
        params["vae"] = vas[0][1]["inputs"].get("vae_name")

    # 尺寸
    lat = _find(nodes, "EmptyLatentImage")
    if lat:
        params["bw"] = lat[0][1]["inputs"].get("width")
        params["bh"] = lat[0][1]["inputs"].get("height")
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
        if node.get("class_type") == "CLIPTextEncode":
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
