# -*- coding: utf-8 -*-
"""提示词语法：随机分支 {a|b} 与通配符 __name__（data/wildcards/*.txt）。

- 只用任务 seed 派生随机，保证同种子可复现；
- 权重语法 (word:1.2) 原样保留：ComfyUI 的 sd1_clip 支持，其他文本编码器是否生效取决于底模；
- 解析失败只告警，不阻断生成。
"""
import os
import random
import re

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DIR = os.path.join(HERE, "data", "wildcards")

_BRACE = re.compile(r"\{([^{}]*)\}")
_WILD = re.compile(r"__([^_\s{}]+)__")


def _pick(rng: random.Random, raw: str) -> str:
    options = [x.strip() for x in raw.split("|")]
    options = [x for x in options if x] or [raw.strip()]
    return rng.choice(options)


def _wildcard_file(name: str, base: str) -> str:
    safe = name.replace("..", "").replace("/", "").replace("\\", "").strip()
    for cand in (safe + ".txt", safe):
        path = os.path.join(base, cand)
        if os.path.isfile(path):
            return path
    return ""


def expand_prompt(text: str, seed: int = 0, wildcard_dir: str | None = None) -> tuple[str, list[str]]:
    """展开随机分支与通配符；返回 (结果, 告警)。"""
    src = text or ""
    if not src or ("{" not in src and "__" not in src):
        return src, []
    base = wildcard_dir or DEFAULT_DIR
    rng = random.Random(int(seed or 0))
    warnings: list[str] = []
    out = src

    for _ in range(3):
        changed = False
        while True:
            m = _BRACE.search(out)
            if not m:
                break
            out = out[:m.start()] + _pick(rng, m.group(1)) + out[m.end():]
            changed = True

        def repl(match: re.Match) -> str:
            nonlocal changed
            name = match.group(1)
            path = _wildcard_file(name, base)
            if not path:
                if name not in warnings:
                    warnings.append(f"通配符 __{name}__ 不存在（放到 data/wildcards/{name}.txt）")
                return match.group(0)
            try:
                with open(path, encoding="utf-8") as f:
                    lines = [ln.strip() for ln in f if ln.strip() and not ln.strip().startswith("#")]
            except Exception:
                lines = []
            if not lines:
                if name not in warnings:
                    warnings.append(f"通配符 __{name}__ 文件为空")
                return match.group(0)
            changed = True
            return rng.choice(lines)

        out = _WILD.sub(repl, out)
        if not changed:
            break

    if "{" in out or "}" in out:
        warnings.append("存在未闭合的 { }，已按原文保留")
    return out, warnings
