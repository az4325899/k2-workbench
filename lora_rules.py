# -*- coding: utf-8 -*-
"""LoRA 规则：分类、兼容判定、候选池、随机/分组抽取。

不反向依赖 core；默认底模通过 core.DEFAULTS 惰性读取，便于测试替换。
"""
import json
import os
import re
import struct

from paths import LORA_DIR


_COMPAT_RESOLVER = None


def set_compat_resolver(fn) -> None:
    """由 library 注册：用「实测加载记录」覆盖纯键匹配判断（避免误杀）。"""
    global _COMPAT_RESOLVER
    _COMPAT_RESOLVER = fn


def _default_unet() -> str:
    try:
        import core
        return core.DEFAULTS.get("unet") or ""
    except Exception:
        return ""


def lora_category(name: str, note: dict | None = None) -> str:
    note = note or {}
    src = str(note.get("src", "")).lower()
    if "官方" in str(note.get("src", "")) or "official" in src or             re.match(r"^krea2_(darkbrush|dotmatrix|kidsdrawing|neondrip|rainywindow|retroanime|softwatercolor|sunsetblur|vintagetarot)", name):
        return "官方风格"
    if re.search(r"niji|kazutake|kieed|endfi|anime in real|画风|style", src + name.lower()):
        return "画师画风"
    if re.search(r"auroral|masterpiece|quality", src + name.lower()):
        return "光影画质"
    if re.search(r"priestess|character|角色", src + name.lower()):
        return "角色"
    return "其他"

ARCH_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "lora_arch.json")

_COMPAT_CACHE: dict = {}

_UNET_INDEX: dict = {}

def _st_header(path: str):
    """只读 safetensors 的 JSON 头部（不加载权重，几毫秒）。"""
    try:
        import struct
        with open(path, "rb") as f:
            n = struct.unpack("<Q", f.read(8))[0]
            if n <= 0 or n > 64 * 1024 * 1024:
                return None
            return json.loads(f.read(n).decode("utf-8"))
    except Exception:
        return None

def lora_match(name: str, unet_name: str | None = None) -> dict:
    """LoRA 与 UNET 的权重键匹配率（真实证据，不是文件名判断）。"""
    _compat_load()
    unet = unet_name or _default_unet()
    key = unet + "|" + name
    if key in _COMPAT_CACHE:
        return _COMPAT_CACHE[key]
    mods = _lora_modules(name)
    idx = _unet_index(unet)
    if not mods:
        out = {"ratio": 0.0, "matched": 0, "total": 0, "arch": "unknown",
               "evidence": "无法读取 LoRA 权重键"}
    elif not idx:
        out = {"ratio": 0.0, "matched": 0, "total": len(mods), "arch": "unknown",
               "evidence": "无法读取 UNET 权重键（模型文件缺失）"}
    else:
        hit = sum(1 for m in mods if m in idx)
        ratio = hit / len(mods)
        if ratio >= 0.8:
            arch, evidence = "krea2", "权重键匹配 %d/%d" % (hit, len(mods))
        elif ratio >= 0.2:
            arch, evidence = "partial", "仅部分匹配 %d/%d" % (hit, len(mods))
        else:
            arch, evidence = "mismatch", "权重键不匹配 %d/%d" % (hit, len(mods))
        out = {"ratio": round(ratio, 3), "matched": hit, "total": len(mods),
               "arch": arch, "evidence": evidence}
    _COMPAT_CACHE[key] = out
    _compat_save()
    return out

def lora_compat(name: str, nt: dict | None = None, unet_name: str | None = None) -> dict:
    """兼容性结论：compatible / partial / incompatible / unverified。

    依据权重键与当前 UNET 的实际匹配率；文件名与备注只作辅助，不参与判定。
    """
    if _COMPAT_RESOLVER and not unet_name:
        try:
            got = _COMPAT_RESOLVER(name)
            if got:
                return got
        except Exception:
            pass
    m = lora_match(name, unet_name)
    r = m["ratio"]
    if m["total"] == 0:
        status = "unverified"
    elif r >= 0.8:
        status = "preliminary"      # 键匹配高＝初步匹配，不等于已验证
    elif r >= 0.2:
        status = "partial"
    else:
        status = "unverified"      # 键名匹配对 diffusers 命名会误判，低匹配不能直接判死
    return dict(m, status=status, name=name)

def compatible_loras(lib: list[str], nt: dict | None = None,
                     unet_name: str | None = None) -> tuple[list[str], list[dict]]:
    """返回 (可安全挂载列表, 被排除列表)。只有键匹配率 ≥80% 才算兼容。"""
    ok, bad = [], []
    for n in lib:
        c = lora_compat(n, nt, unet_name)
        if c["status"] in ("verified", "preliminary", "compatible"):
            ok.append(n)
        else:
            bad.append(c)
    return ok, bad

def build_pool(s: dict, lib: list[str], nt: dict) -> list[str]:
    """随机候选池。

    - 只收键匹配率 ≥80% 的 LoRA；不匹配/未验证的一律不入池，更不回退整库。
    - 任何模式下 on=false / loraDisabled / loraExclude 都不参与。
    """
    mode = s.get("loraPool") or "all_krea"
    ok, _bad = compatible_loras(lib, nt, s.get("unet"))
    disabled = set(s.get("loraExclude") or []) | set(s.get("loraDisabled") or [])
    for l in (s.get("loraFixed") or []):
        if l.get("name") and l.get("on") is False:
            disabled.add(l["name"])
    ok = [n for n in ok if n not in disabled]

    if mode == "custom":
        return [n for n in (s.get("loraPicks") or []) if n in ok]
    if mode == "all":
        return list(ok)
    if mode == "category":
        cat = s.get("loraCategory") or "官方风格"
        return [n for n in ok if lora_category(n, (nt or {}).get(n)) == cat]
    if mode == "groups":
        names = []
        for g in (s.get("loraGroups") or []):
            for n in (g.get("members") or []):
                if n in ok and n not in names:
                    names.append(n)
        return names
    if mode == "workflow":
        return [l["name"] for l in (s.get("loraFixed") or [])
                if l.get("name") in ok and l.get("on") is not False]
    krea = [n for n in ok if re.search(r"krea|niji|kazutake|kieed|endfi", n, re.I)]
    for k in (nt or {}):
        if k in ok and k not in krea:
            if "krea" in json.dumps((nt or {}).get(k) or {}, ensure_ascii=False).lower():
                krea.append(k)
    return krea

def lora_pool_diag(s: dict, lib: list[str], nt: dict) -> str:
    """随机池为空时给出可执行的中文原因；正常则返回空串。不静默改参数。"""
    mode = s.get("loraMode") or "random"
    if mode in ("none", "fixed"):
        return ""
    if build_pool(s, lib, nt):
        return ""
    pm = s.get("loraPool") or "all_krea"
    if pm == "custom":
        picks = s.get("loraPicks") or []
        if not picks:
            return "LoRA 随机池是「自定义」但一个都没选，本张不会挂 LoRA"
        ok, _ = compatible_loras(lib, nt, s.get("unet"))
        miss = [n for n in picks if n not in ok]
        return f"自定义池 {len(miss)}/{len(picks)} 个不兼容或被禁用，本张不会挂 LoRA"
    if pm == "category":
        return f"分类「{s.get('loraCategory')}」没有兼容且启用的 LoRA，本张不会挂 LoRA"
    if pm == "groups":
        if not (s.get("loraGroups") or []):
            return "分类型随机还没配置分组，本张不会挂 LoRA"
        return "分类型随机的分组里没有兼容且启用的 LoRA，本张不会挂 LoRA"
    return "没有兼容且启用的 LoRA，本张不会挂 LoRA"

def mulberry32(a: int):
    state = a & 0xFFFFFFFF

    def rnd():
        nonlocal state
        state = (state + 0x6D2B79F5) & 0xFFFFFFFF
        t = state
        t = (t ^ (t >> 15)) * (t | 1) & 0xFFFFFFFF
        t ^= (t + ((t ^ (t >> 7)) * (t | 61) & 0xFFFFFFFF)) & 0xFFFFFFFF
        return ((t ^ (t >> 14)) & 0xFFFFFFFF) / 4294967296

    return rnd

def resolve_group_loras(s: dict, seed: int, idx: int, lib: list[str], nt: dict) -> list[dict]:
    """分类型随机：每个分组只从自己的成员里抽 min–max 个，再合并。

    同一 seed/idx 结果固定；分组之间互不串池，禁用/不兼容/已抽中的自动跳过。
    """
    groups = [g for g in (s.get("loraGroups") or []) if isinstance(g, dict)]
    ok, _bad = compatible_loras(lib, nt, s.get("unet"))
    ok_set = set(ok)
    disabled = set(s.get("loraExclude") or []) | set(s.get("loraDisabled") or [])
    rs = int(s.get("loraSeed") or 0) or seed
    rnd = mulberry32((rs ^ ((idx + 1) * 2654435761)) & 0xFFFFFFFF)
    wmin, wmax = sorted([float(s.get("loraWMin", 0.3)), float(s.get("loraWMax", 0.85))])
    clip_from_fixed = {l["name"]: float(l.get("clipWeight") or 0)
                       for l in (s.get("loraFixed") or []) if l.get("name")}
    out: list[dict] = []
    seen: set[str] = set()
    for g in groups:
        members = [n for n in (g.get("members") or [])
                   if n and n not in seen and n not in disabled and n in ok_set]
        if not members:
            continue
        try:
            lo = max(0, int(g.get("min", 1)))
            hi = max(0, int(g.get("max", lo)))
        except Exception:
            lo, hi = 1, 1
        if hi < lo:
            lo, hi = hi, lo
        k = min(len(members), lo + int(rnd() * (hi - lo + 1)))
        arr = list(members)
        for i in range(len(arr) - 1, 0, -1):
            j = int(rnd() * (i + 1))
            arr[i], arr[j] = arr[j], arr[i]
        for n in arr[:k]:
            w = round((wmin + rnd() * (wmax - wmin)) * 20) / 20
            out.append({"name": n, "weight": max(0.05, round(w, 2)),
                        "clipWeight": clip_from_fixed.get(n, 0.0)})
            seen.add(n)
    cap = float(s.get("loraWSumMax") or 0)
    if cap > 0 and len(out) > 1:
        total = sum(x["weight"] for x in out)
        if total > cap:
            r = cap / total
            for x in out:
                x["weight"] = max(0.05, round(x["weight"] * r, 2))
    return out

def resolve_loras(s: dict, seed: int, idx: int, lib: list[str], nt: dict) -> list[dict]:
    """返回 [{name, weight, clipWeight}]；随机逻辑与前端一致，保证可复现。"""
    mode = s.get("loraMode") or "random"
    disabled = set(s.get("loraDisabled") or []) | set(s.get("loraExclude") or [])
    fixed = [l for l in (s.get("loraFixed") or [])
             if l.get("name") and l.get("on") is not False and l["name"] not in disabled]
    if mode == "none":
        return []
    if mode == "fixed":
        return [{"name": l["name"], "weight": round(float(l.get("weight", 1.0)), 2),
                 "clipWeight": round(float(l.get("clipWeight") or 0), 3)} for l in fixed]
    if mode in ("random", "custom_pool") and str(s.get("loraPool") or "") == "groups":
        return resolve_group_loras(s, seed, idx, lib, nt)

    core = ([l for l in (s.get("loraCore") or []) if l.get("name") and l.get("on") is not False]
            if mode == "core_aux" else [])
    pool = build_pool(s, lib, nt)
    if mode == "core_aux":
        pool = [n for n in (s.get("loraAux") or []) if n in lib] or pool
    exclude = set(s.get("loraExclude") or [])
    pool = [n for n in pool if n not in exclude and n not in {c["name"] for c in core}]
    if not pool and not core:
        return []

    rs = int(s.get("loraSeed") or 0) or seed
    rnd = mulberry32((rs ^ ((idx + 1) * 2654435761)) & 0xFFFFFFFF)
    lo = int(min(s.get("loraMin", 1), s.get("loraMax", 3)))
    hi = int(max(s.get("loraMin", 1), s.get("loraMax", 3)))
    lo = max(0, lo - len(core))
    hi = max(0, hi - len(core))
    k = min(len(pool), lo + int(rnd() * (hi - lo + 1))) if pool else 0

    arr = list(pool)
    for i in range(len(arr) - 1, 0, -1):
        j = int(rnd() * (i + 1))
        arr[i], arr[j] = arr[j], arr[i]

    wmin, wmax = sorted([float(s.get("loraWMin", 0.3)), float(s.get("loraWMax", 0.85))])
    out = [{"name": c["name"], "weight": round(float(c.get("weight", 1.0)), 2),
            "clipWeight": float(c.get("clipWeight") or 0)} for c in core]
    wf_clip = {l["name"]: float(l.get("clipWeight") or 0) for l in fixed}
    for n in arr[:k]:
        w = round((wmin + rnd() * (wmax - wmin)) * 20) / 20
        out.append({"name": n, "weight": max(0.05, round(w, 2)), "clipWeight": wf_clip.get(n, 0.0)})

    cap = float(s.get("loraWSumMax") or 0)
    if cap > 0 and len(out) > 1:
        total = sum(x["weight"] for x in out)
        if total > cap:
            r = cap / total
            for x in out:
                x["weight"] = max(0.05, round(x["weight"] * r, 2))
    return out


def _compat_load():
    if _COMPAT_CACHE:
        return
    try:
        with open(ARCH_FILE, encoding="utf-8") as f:
            _COMPAT_CACHE.update(json.load(f))
    except Exception:
        pass

def _compat_save():
    try:
        os.makedirs(os.path.dirname(ARCH_FILE), exist_ok=True)
        with open(ARCH_FILE, "w", encoding="utf-8") as f:
            json.dump(_COMPAT_CACHE, f, ensure_ascii=False, indent=0)
    except Exception:
        pass

def _unet_index(unet_name: str) -> set:
    """UNET 的模块路径前缀集合（判断 LoRA 目标模块是否真实存在）。"""
    if unet_name in _UNET_INDEX:
        return _UNET_INDEX[unet_name]
    idx = set()
    path = _find_model_file("unet", unet_name)
    hdr = _st_header(path) if path else None
    if hdr:
        for k in hdr:
            if k == "__metadata__":
                continue
            m = re.sub(r"\.(weight_scale|scale|weight|bias|comfy_quant)$", "", k)
            parts = m.split(".")
            for i in range(1, len(parts) + 1):
                idx.add(".".join(parts[:i]))
    _UNET_INDEX[unet_name] = idx
    return idx

def _lora_modules(name: str) -> list:
    """LoRA 的目标模块路径（统一 kohya / diffusers / Comfy 三种命名）。"""
    path = _find_model_file("lora", name)
    hdr = _st_header(path) if path else None
    if not hdr:
        return []
    out = []
    for k in hdr:
        if k == "__metadata__":
            continue
        if k.endswith(".alpha"):
            k2 = k[:-6]
        elif k.endswith(".lora_A.weight") or k.endswith(".lora_B.weight"):
            k2 = k.rsplit(".lora_", 1)[0]
        else:
            continue
        for pre in ("model.diffusion_model.", "diffusion_model.", "transformer."):
            if k2.startswith(pre):
                k2 = k2[len(pre):]
                break
        if k2.startswith("lora_te") or k2.startswith("text_encoders") or k2.startswith("te_"):
            continue
        if k2.startswith("lora_unet_"):
            k2 = k2[len("lora_unet_"):]
        if k2.startswith("lora_"):
            continue
        out.append(k2.replace("_", "."))
    return out


def _find_model_file(kind: str, name: str) -> str:
    """在 ComfyUI 的模型目录里找文件（用于读取权重键）。"""
    if not name:
        return ""
    dirs = {"unet": ["diffusion_models", "unet"], "lora": ["loras"]}.get(kind, [])
    base = os.path.dirname(LORA_DIR)
    for d in dirs:
        p = os.path.join(base, d, name)
        if os.path.isfile(p):
            return p
    return ""










