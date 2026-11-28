# -*- coding: utf-8 -*-
"""仅用于本地端到端验收的 OpenAI 兼容模拟服务（不联网、不产生费用）。

它返回固定结构，用于验证 KREA STUDIO 的解析/校验/入队链路；
不得作为「真实 AI 输出」对外声明。
"""
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def make_items(n: int) -> list:
    base = [
        ("巨型结构下的孤独身影", "以巨物与人的尺度反差建立压迫感",
         "A lone figure in a weathered coat stands on a rain-slicked plaza, dwarfed by a colossal "
         "concrete monolith that disappears into low clouds, shot on a 24mm lens from a low angle, "
         "cold cyan light raking across wet stone, fine mist suspended in the air"),
        ("午夜霓虹的回眸", "雨夜街头与冷暖光交错的瞬间",
         "A woman with a blunt black bob turns her head over one shoulder on a narrow neon-lit alley, "
         "magenta signage reflecting in puddles, shallow depth of field at f/1.4, steam drifting "
         "between her and the camera, cinematic teal shadows"),
        ("悬浮城市的黄昏", "超现实空间叠压与暖冷分离",
         "An impossible city of floating sandstone platforms drifts above a amber desert at dusk, "
         "tiny bridges and staircases connecting the slabs, warm rim light on every edge, "
         "wide aerial composition with layered foreground rock"),
    ]
    out = []
    for i in range(n):
        t, c, p = base[i % len(base)]
        extra = ["", " with drifting embers in the foreground", " under a low bank of moving fog",
                 " framed through a broken archway", " with wet reflections doubling the scene"][i % 5]
        out.append({"title": f"{t} {i + 1}", "concept": c, "prompt": p + extra,
                    "negative": "blurry, low contrast",
                    "tags": ["巨大尺度对比", "电影级光影"],
                    "locked_tags": [],
                    "suggested_lora_categories": ["style"],
                    "ratio_suggestion": "2:3"})
    return out


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.endswith("/models"):
            return self._json({"data": [{"id": "mock-krea-writer"}, {"id": "mock-2"}]})
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode("utf-8", "ignore")
        try:
            body = json.loads(raw or "{}")
        except Exception:
            body = {}
        want = 3
        for m in re.finditer(r"生成\s*(\d+)\s*条|count[^0-9]{0,6}(\d+)", json.dumps(body, ensure_ascii=False)):
            g = [x for x in m.groups() if x]
            if g:
                want = max(1, min(20, int(g[0])))
                break
        content = json.dumps({"items": make_items(want)}, ensure_ascii=False)
        return self._json({"id": "mock", "choices": [{"index": 0, "message": {"role": "assistant", "content": content},
                                                      "finish_reason": "stop"}],
                           "usage": {"prompt_tokens": 100, "completion_tokens": 300}})


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 8799), H).serve_forever()
