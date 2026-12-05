# -*- coding: utf-8 -*-
"""把 Danbooru 标签包导入 Studio 的标签超市（可重复执行，只补差集）。

数据源：`data/tagpack/danbooru.csv`
  列：tag, category, post_count, aliases, name_zh, note
  category：0=通用 1=画师 3=作品 4=角色 5=元数据

导入策略：
- 角色 / 作品 / 画师 / 画质按 Danbooru 原始分类分别落库；
- 通用标签按英文词元计分分进 8 个可浏览的子类；
- 新分类的随机抽取数量设 0，不影响现有「标签抽卡」的行为；
- 以英文片段（去下划线）去重，已存在的跳过，因此可反复运行。

用法：
  python tools/import_tagpack.py --dry-run
  python tools/import_tagpack.py --apply
"""
import argparse
import csv
import json
import os
import re
import sqlite3
import time

HERE = os.path.dirname(os.path.abspath(__file__))
STUDIO = os.path.dirname(HERE)
DB = os.path.join(STUDIO, "data", "studio.db")
CSV_PATH = os.path.join(STUDIO, "data", "tagpack", "danbooru.csv")

QUOTA = {
    "角色（在线）": 2000,
    "作品（在线）": 1200,
    "画师（在线）": 500,
    "画质与负面（在线）": 500,
}
GENERAL_GROUP_QUOTA = 500
GENERAL_FALLBACK_QUOTA = 1200

RULES = [
    ("人物与身体（在线）", """girl boy woman man female male hair eye eyes face breast breasts
        skin thigh thighs leg legs arm arms hand hands body ear ears tail horn horns wing wings navel
        teeth muscular freckles eyebrows eyelashes nipples nipple penis vagina anus pussy
        cum stomach waist hip hips shoulder shoulders back neck head nose mouth""".split()),
    ("服装与配饰（在线）", """dress shirt skirt pants shorts jacket coat hat cap glove gloves sock
        socks shoe shoes boot boots uniform kimono yukata robe armor necklace jewelry earring earrings
        ring glasses mask belt scarf cape ribbon bow necktie swimsuit bikini bra panties lingerie
        leotard hoodie sweater vest cloak stockings pantyhose thighhighs garter suspenders apron
        headband headwear hairband hairclip bracelet choker pendant tiara crown veil sash tights""".split()),
    ("表情与情绪（在线）", """smile smiling grin blush blushing crying tears teary angry anger sad
        sadness expression expressions laughing laugh embarrassed pout pouting surprised shocked smirk
        frown scared worried sleepy yawn sigh disgust arousal happy happiness emotion open_mouth closed_mouth
        parted_lips half-closed_eyes closed_eyes one_eye_closed rolling_eyes tears_of_joy""".split()),
    ("动作与姿势（在线）", """standing sitting lying kneeling squatting running walking jumping
        posing pose holding looking leaning reaching spread crossed crossed_legs crossed_arms arms_up
        bent_over stretching dancing riding sleeping eating drinking reading writing fighting hugging
        kissing carrying climbing falling flying swimming pointing waving peace_sign hand_up hands_up
        hand_on arms_behind_back workout""".split()),
    ("场景与背景（在线）", """background sky tree trees water ocean sea forest city street room indoors
        outdoors building flower flowers cloud clouds mountain snow rain night day sunset sunrise beach
        garden window bed chair table ruins space underwater cave desert field grass river lake boat
        train car bicycle scenery landscape""".split()),
    ("光影与色彩（在线）", """light lights shadow shadows glow glowing color colors colored red blue
        green yellow pink purple white black golden neon gradient sunlight moonlight backlight
        rim_light reflection reflections sparkle sparkles flare contrast""".split()),
    ("构图与镜头（在线）", """close-up closeup full_body upper_body cowboy_shot from_above from_below
        from_side from_behind perspective perspectives depth_of_field bokeh blurry fisheye wide_shot
        panorama portrait profile symmetry framing dutch_angle vanishing_point composition""".split()),
    ("风格与画质（在线）", """style styles anime realistic photo photorealistic sketch watercolor
        monochrome lineart pixel pixel_art 3d render rendering highres absurdres quality traditional
        impasto retro vintage cyberpunk pixelated""".split()),
]
FALLBACK_GENERAL = "通用·其他（在线）"


def spaced(tag: str) -> str:
    s = tag.replace("\\(", "(").replace("\\)", ")").replace("_", " ")
    return re.sub(r"\s+", " ", s).strip()


def read_rows():
    rows = []
    with open(CSV_PATH, encoding="utf-8-sig", newline="") as f:
        for r in csv.reader(f):
            if len(r) < 6:
                continue
            tag, cat, count, _aliases, zh, _note = r[:6]
            if not tag or not cat.isdigit() or not count.isdigit():
                continue
            rows.append({"tag": tag, "cat": int(cat), "count": int(count), "zh": zh.strip()})
    return rows


def pick(rows, cats, quota):
    out = [r for r in rows if r["cat"] in cats]
    out.sort(key=lambda r: -r["count"])
    return out[:quota]


def group_general(rows):
    """按词元命中数分组；同分取靠前的一组，全不命中进「其他」。"""
    buckets = {name: [] for name, _ in RULES}
    buckets[FALLBACK_GENERAL] = []
    for r in rows:
        parts = set(re.split(r"[_\-\s]+", r["tag"].lower()))
        parts |= {re.sub(r"^\d+", "", x) for x in parts} - {""}
        best, best_score = FALLBACK_GENERAL, 0
        for name, keys in RULES:
            score = 0
            for k in keys:
                kt = [x for x in re.split(r"[_\-\s]+", k.lower()) if x]
                if kt and all(x in parts for x in kt):
                    score += 2 if len(kt) > 1 else 1
            if score > best_score:
                best, best_score = name, score
        buckets[best].append(r)
    return buckets


def ensure_category(c, name, order_no, note):
    row = c.execute("SELECT id FROM insp_categories WHERE name=?", (name,)).fetchone()
    if row:
        return row[0], False
    ts = int(time.time())
    cur = c.execute(
        "INSERT INTO insp_categories(name,order_no,draw_min,draw_max,note,created_at,updated_at)"
        " VALUES(?,?,0,0,?,?,?)", (name, order_no, note, ts, ts))
    return cur.lastrowid, True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正写入；缺省只统计")
    args = ap.parse_args()
    if not os.path.isfile(CSV_PATH):
        raise SystemExit(f"缺少标签包：{CSV_PATH}")
    rows = read_rows()

    # 通用池先用全部候选分组，再按组取热门，避免「其他」吞掉一半
    general_pool = [r for r in rows
                    if r["cat"] == 0 and (r["zh"] or r["count"] >= 1500)]
    buckets = group_general(general_pool)
    plan = [
        ("角色（在线）", pick(rows, {4}, QUOTA["角色（在线）"])),
        ("作品（在线）", pick(rows, {3}, QUOTA["作品（在线）"])),
        ("画师（在线）", pick(rows, {1}, QUOTA["画师（在线）"])),
        ("画质与负面（在线）", pick(rows, {5}, QUOTA["画质与负面（在线）"])),
    ]
    for name, items in buckets.items():
        if not items:
            continue
        items.sort(key=lambda r: -r["count"])
        cap = GENERAL_FALLBACK_QUOTA if name == FALLBACK_GENERAL else GENERAL_GROUP_QUOTA
        plan.append((name, items[:cap]))

    for name, items in plan:
        print(f"{name:16s} {len(items):5d}")
    print(f"{'合计':16s} {sum(len(v) for _, v in plan):5d}")
    if not args.apply:
        print("dry-run：未写入。加 --apply 执行。")
        return

    conn = sqlite3.connect(DB, timeout=30)
    conn.execute("PRAGMA busy_timeout=20000")
    inserted = skipped = 0
    created = []
    with conn:
        existing = {str(r[0]).strip().lower()
                    for r in conn.execute("SELECT fragment FROM insp_tags") if r[0]}
        order_base = conn.execute("SELECT COALESCE(MAX(order_no),0) FROM insp_categories").fetchone()[0]
        for i, (name, items) in enumerate(plan, 1):
            cid, made = ensure_category(conn, name, order_base + i, "在线标签包导入，默认不参与随机抽卡")
            if made:
                created.append(name)
            for rank, r in enumerate(items):
                frag = spaced(r["tag"])
                key = frag.lower()
                if not frag or key in existing:
                    skipped += 1
                    continue
                cn = r["zh"] or frag
                ts = int(time.time())
                conn.execute(
                    "INSERT INTO insp_tags(category_id,name_cn,name_en,fragment,meaning,guide,"
                    "synonyms,excludes,tag_pairs,weight,fav,use_count,status_note,sort_no,"
                    "hard_exclude,created_at,updated_at)"
                    " VALUES(?,?,?,?,'','','[]','[]','[]',1.0,0,0,'',?,0,?,?)",
                    (cid, cn, frag, frag, rank, ts, ts))
                existing.add(key)
                inserted += 1
    total = conn.execute("SELECT COUNT(*) FROM insp_tags").fetchone()[0]
    conn.close()
    print(json.dumps({"inserted": inserted, "skipped": skipped, "newCategories": created,
                      "totalTags": total}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
