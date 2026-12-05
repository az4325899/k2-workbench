# -*- coding: utf-8 -*-
"""RC1.6 —— 标签驱动提示词系统（分类 / 标签 / 抽卡 / 配方 / 提示词资产 / 推荐 / 备份）。

设计约束：
  * 不新建数据库连接池，全部复用 core.DB（DBH: q/x/many/get_settings/set_settings/conn）。
  * 表名统一 insp_ 前缀 + 模块内延迟建表，首次请求（或 main 调用 ensure()）时创建。
  * 初始分类/标签只作为「可编辑的种子数据」插入一次（insp_meta.seeded）。
  * 所有写操作返回最新对象；错误统一 HTTPException(400/404/409)，detail 中文。
  * 抽卡完全可复现：同一 seed + 同一配置 + 同一标签库 → 同一结果。
"""
from __future__ import annotations

import csv
import io
import json
import random
import threading
from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException, Query
from fastapi.responses import PlainTextResponse

import core

router = APIRouter(prefix="/api/inspiration", tags=["inspiration"])

_ENSURE_LOCK = threading.Lock()
_READY: dict[str, Any] = {"key": None}

SEED_VERSION = 1


# ================================================================= 建表 / 种子
DDL = """
CREATE TABLE IF NOT EXISTS insp_meta(
  key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS insp_categories(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
  order_no INTEGER DEFAULT 0, draw_min INTEGER DEFAULT 1, draw_max INTEGER DEFAULT 1,
  note TEXT DEFAULT '', created_at INTEGER, updated_at INTEGER);
CREATE TABLE IF NOT EXISTS insp_tags(
  id INTEGER PRIMARY KEY AUTOINCREMENT, category_id INTEGER NOT NULL,
  name_cn TEXT NOT NULL, name_en TEXT DEFAULT '', fragment TEXT DEFAULT '',
  meaning TEXT DEFAULT '', guide TEXT DEFAULT '',
  synonyms TEXT DEFAULT '[]', excludes TEXT DEFAULT '[]', tag_pairs TEXT DEFAULT '[]',
  weight REAL DEFAULT 1.0, fav INTEGER DEFAULT 0, use_count INTEGER DEFAULT 0,
  last_used_at INTEGER, status_note TEXT DEFAULT '', sort_no INTEGER DEFAULT 0,
  hard_exclude INTEGER DEFAULT 0, created_at INTEGER, updated_at INTEGER);
CREATE INDEX IF NOT EXISTS idx_insp_tags_cat ON insp_tags(category_id, sort_no, id);
CREATE TABLE IF NOT EXISTS insp_recipes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, fav INTEGER DEFAULT 0,
  data TEXT DEFAULT '{}', created_at INTEGER, updated_at INTEGER);
CREATE TABLE IF NOT EXISTS insp_prompts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT DEFAULT '', concept TEXT DEFAULT '',
  prompt TEXT NOT NULL, negative TEXT DEFAULT '', tags TEXT DEFAULT '[]',
  tag_ids TEXT DEFAULT '[]', fav INTEGER DEFAULT 0, rating INTEGER DEFAULT 0,
  use_count INTEGER DEFAULT 0, last_used_at INTEGER, source TEXT DEFAULT 'manual',
  recipe_id INTEGER, created_at INTEGER, updated_at INTEGER);
CREATE INDEX IF NOT EXISTS idx_insp_prompts_time ON insp_prompts(id DESC);
CREATE TABLE IF NOT EXISTS insp_draw_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, seed INTEGER, exclude_recent INTEGER DEFAULT 0,
  draws TEXT DEFAULT '[]', picks TEXT DEFAULT '[]', by_category TEXT DEFAULT '{}',
  warnings TEXT DEFAULT '[]', created_at INTEGER);
CREATE TABLE IF NOT EXISTS insp_backup(
  id INTEGER PRIMARY KEY AUTOINCREMENT, mode TEXT DEFAULT '', payload TEXT,
  created_at INTEGER);
"""

# 11 个初始分类：name, draw_min, draw_max, note
SEED_CATEGORIES = [
    ("人物及主体", 1, 1, "人物、角色、身份、幻想生物、建筑与场景主体"),
    ("动作与姿态", 1, 1, "站姿、动态动作、身体方向、与镜头互动"),
    ("场景与世界观", 1, 1, "宇宙空间、未来都市、工业建筑、自然风景、超现实空间"),
    ("艺术风格", 2, 2, "超色彩、极繁主义、超现实、日系插画、写实摄影、电影CG"),
    ("构图与视觉张力", 1, 2, "极端透视、尺度对比、非对称、前中后景层次"),
    ("镜头语言", 1, 1, "焦段、机位、景别、视角"),
    ("色彩美学", 1, 2, "撞色、冷暖对比、饱和度与色彩关系"),
    ("光影", 1, 2, "硬光柔光、轮廓光、体积光、电影级布光"),
    ("材质与画面质感", 2, 3, "线条、纹理、笔触、皮肤与细节质感"),
    ("排版与平面设计", 0, 1, "海报、网格、字体、编辑式版式"),
    ("反向及排除标签", 0, 0, "不希望出现的画风、构图、材质与常见生成缺陷"),
]

# 每个分类 6-15 个标签：(name_cn, name_en, fragment, meaning, guide)
SEED_TAGS: dict[str, list[tuple]] = {
    "人物及主体": [
        ("未来都市少女", "futuristic city girl", "a young woman in layered futuristic streetwear, holographic accessories",
         "未来都市背景下的年轻女性主体", "写清服装层级与材质，用环境光反射体现未来感，而非只堆科幻词汇。"),
        ("机械改造人", "cybernetic augmented human", "a human figure with visible cybernetic prosthetics and panel seams",
         "带明显机械义体的人类主体", "明确义体部位与材质接缝，让机械与皮肤形成质感对比。"),
        ("巨型宇宙实体", "colossal cosmic entity", "an immense cosmic entity looming over the horizon, astronomical scale",
         "尺度远超常理的宇宙级存在", "用参照物建立体量，保留可辨识轮廓，不要用广角透视虚构巨大感。"),
        ("幻想骑士", "fantasy knight", "a battle-worn fantasy knight in ornate plate armor",
         "幻想世界观中的重甲战士", "突出甲片层次与磨损痕迹，武器与姿态要服务于叙事。"),
        ("赛博僧侣", "cyber monk", "a serene cyber monk in layered robes with glowing circuitry",
         "融合宗教感与科技感的修行者", "用布料与光路混合塑造静穆气质，避免变成普通科幻士兵。"),
        ("深海异形", "deep-sea alien creature", "a bioluminescent deep-sea creature with translucent membranes",
         "深海环境中的异形生物", "以半透明膜与生物荧光为核心特征，交代水压与悬浮感。"),
        ("复古电影明星", "retro film star", "a 1960s film star with period hairstyle and tailored suit",
         "复古年代感的明星人物", "把握年代发型与服装剪裁，用胶片色调而非现代滤镜。"),
        ("沙漠游牧者", "desert nomad", "a weathered desert nomad wrapped in wind-carved layered fabrics",
         "荒漠环境中的游牧者", "用风沙侵蚀的布料与皮肤质感交代生存环境。"),
        ("拟人化建筑", "anthropomorphic architecture", "an architectural structure with anthropomorphic proportions and facades as garments",
         "以建筑语言构成的人形主体", "让窗格、结构与人体比例互相映射，保持结构合理。"),
    ],
    "动作与姿态": [
        ("漂浮失重", "weightless floating", "floating weightlessly in mid-air, limbs relaxed and suspended",
         "无重力般的悬浮姿态", "四肢要松弛自然，衣物与头发向上飘散强化失重感。"),
        ("高速奔跑", "sprinting at full speed", "sprinting at full speed with strong forward lean and motion blur",
         "高速奔跑的动态瞬间", "重心前倾、手脚交替幅度要大，用局部动态模糊表达速度。"),
        ("回眸瞬间", "glancing back over the shoulder", "glancing back over the shoulder, hair caught mid-swing",
         "身体背向、头部回望的瞬间", "肩颈扭转要符合人体结构，视线落点明确。"),
        ("迎风站立", "standing against the wind", "standing firmly against a strong wind, garments streaming backward",
         "逆风站立的稳定姿态", "用衣料与发丝的统一风向交代风力，身体重心略前压。"),
        ("坠落姿态", "mid-air falling", "falling through the air with limbs trailing upward",
         "空中坠落的失重姿态", "四肢向上拖曳、衣物翻卷，避免像站着悬浮。"),
        ("蜷缩坐姿", "curled seated pose", "curled into a compact seated pose, knees drawn close",
         "收拢身体的坐姿", "强调脊柱曲线与四肢收拢的紧凑感，适合表达情绪。"),
        ("伸手触碰", "reaching out to touch", "one hand reaching out toward an unseen surface",
         "向画面外或物体伸手", "手臂透视缩短要准确，指尖是视觉焦点。"),
        ("与镜头对视", "direct eye contact with camera", "looking directly into the camera lens with calm intensity",
         "主体直视镜头的互动感", "眼神焦点必须落在镜头上，避免视线飘移。"),
        ("舞蹈旋转", "spinning dance motion", "caught mid-spin in a dance, skirt and hair flaring outward",
         "旋转舞蹈的动态瞬间", "用裙摆与发丝的离心展开强化旋转轴心。"),
    ],
    "场景与世界观": [
        ("东京霓虹街头", "neon Tokyo street", "a narrow Tokyo backstreet drenched in neon signage and steam",
         "霓虹密集的东京街巷", "招牌文字只作氛围，重点在灯箱层次与湿地面反射。"),
        ("废弃工业厂区", "abandoned industrial complex", "an abandoned industrial complex with rusted pipes and broken skylights",
         "荒废的重工业厂区", "用锈蚀、积水与破损采光交代时间流逝。"),
        ("哥特式大教堂", "gothic cathedral interior", "the interior of a gothic cathedral with ribbed vaults and stained glass",
         "哥特教堂的内部空间", "强调拱肋结构与彩窗投下的色光，保持建筑逻辑。"),
        ("超现实沙漠", "surreal desert landscape", "a surreal desert with impossible rock formations and a low horizon",
         "超现实的荒漠景观", "用不可能的岩石形态制造异世感，但地平线与光影必须一致。"),
        ("轨道空间站", "orbital space station", "the interior of an orbital space station with panoramic viewports",
         "近地轨道空间站", "用舱体结构与地球弧线建立尺度，金属反射要克制。"),
        ("海底遗迹", "sunken underwater ruins", "sunken ruins beneath a deep ocean, shafts of light from the surface",
         "沉入海底的古代遗迹", "用悬浮颗粒与光束衰减表达水深，结构要有侵蚀痕迹。"),
        ("巨树森林", "colossal primeval forest", "a primeval forest of colossal trees with roots like architecture",
         "巨树构成的原始森林", "用人物或动物作参照体现树体尺度，雾层分隔前后景。"),
        ("未来主义博物馆", "futuristic museum hall", "a vast futuristic museum hall with floating exhibits and polished floors",
         "未来感的展览大厅", "用大面积反光地面与悬浮展品建立空间纵深。"),
        ("云海之上的城市", "city above the clouds", "a city built above a sea of clouds, towers piercing the mist",
         "云层之上的高空城市", "用云海平面作地平线，塔楼要有明确的远近层次。"),
    ],
    "艺术风格": [
        ("超色彩美学", "hypercolor aesthetic", "hypercolor aesthetic, candy-bright hues pushed to maximum saturation",
         "高饱和、糖果般的超色彩风格", "色彩要多但必须分层，主色与点缀色分工明确，避免糊成一片。"),
        ("极繁主义", "maximalism", "maximalist composition dense with ornament and pattern",
         "信息密度极高的极繁风格", "每个区域都要有细节，但需保留一条视觉引导线。"),
        ("超现实主义", "surrealism", "surrealist imagery with dreamlike impossible juxtapositions",
         "梦境般的超现实并置", "物体替换要有内在逻辑，光影统一才能让人信服。"),
        ("日系插画", "Japanese anime illustration", "polished Japanese anime illustration with clean linework and cel shading",
         "日系动画插画风格", "保持线稿干净、赛璐璐分明，避免写实皮肤质感。"),
        ("写实摄影", "photorealistic photography", "photorealistic editorial photography, natural lens characteristics",
         "照片级写实摄影", "交代镜头与光线来源，皮肤与材质要有真实微瑕疵。"),
        ("电影级CG", "cinematic CG render", "cinematic CG render with physically based materials and filmic grading",
         "电影级三维渲染质感", "材质遵循物理规律，调色偏电影胶片而非游戏截图。"),
        ("游戏概念设计", "game concept art", "game concept art with strong silhouette design and readable shapes",
         "游戏概念设定图风格", "优先保证剪影可读性，细节服务于设计说明。"),
        ("解构主义", "deconstructivism", "deconstructivist forms with fractured planes and skewed geometry",
         "破碎、倾斜的解构主义", "让结构碎片有受力逻辑，避免无意义地打碎画面。"),
        ("现代主义平面", "modernist graphic design", "modernist graphic design with bold blocks and restrained palette",
         "现代主义平面构成", "用几何块面与有限色彩建立秩序，留白要主动。"),
    ],
    "构图与视觉张力": [
        ("极端透视", "extreme perspective", "extreme perspective with converging lines rushing to a vanishing point",
         "强烈消失点透视", "消失点位置决定张力方向，线条汇聚必须准确。"),
        ("巨大尺度对比", "extreme scale contrast", "extreme scale contrast between a tiny human figure and a colossal structure",
         "以大小反差制造震撼", "必须有明确参照物，避免仅靠广角畸变假装巨大。"),
        ("非对称构图", "asymmetrical composition", "deliberately asymmetrical composition weighted to one side",
         "重心偏移的非对称布局", "留白侧要承担呼吸感，不能显得没画完。"),
        ("前中后景层次", "layered foreground midground background", "clear foreground, midground and background layers with atmospheric depth",
         "三层空间纵深", "每层用清晰度与对比度区分，雾化只作用于远景。"),
        ("突破画框", "breaking the frame", "subject breaking out of the frame, elements cropped by the border",
         "主体冲出画面的构图", "被裁切的部位要自然，视线引导向画外。"),
        ("空间拼贴", "spatial collage", "spatial collage of fragmented scenes stitched into one frame",
         "多空间拼贴进同一画面", "拼接边界要有过渡逻辑，光影尽量统一。"),
        ("对角线动势", "diagonal dynamic composition", "strong diagonal composition driving motion across the frame",
         "沿对角线组织的动势", "主要形体与视线都沿对角线排布，避免平行堆叠。"),
        ("极简留白", "minimalist negative space", "minimalist composition with vast negative space around a small subject",
         "大面积留白突出主体", "留白不是空白，要有微弱渐变或质感支撑。"),
    ],
    "镜头语言": [
        ("超广角", "ultra-wide angle lens", "shot on an ultra-wide lens, exaggerated depth and edge stretch",
         "超广角镜头的空间夸张", "边缘拉伸要有节制，主体不要放在畸变最严重处。"),
        ("低机位仰拍", "low-angle upward shot", "low-angle shot looking up at the subject",
         "低机位向上仰拍", "仰拍强化压迫感与高度，地平线压低。"),
        ("俯拍视角", "high-angle overhead shot", "high-angle overhead view flattening the scene into pattern",
         "高机位俯视", "俯拍会把场景压成图形，注意投影方向一致。"),
        ("长焦压缩", "telephoto compression", "telephoto compression stacking distant layers tightly",
         "长焦压缩前后景距离", "层与层之间用空气感分隔，避免贴成一张纸。"),
        ("微距特写", "macro close-up", "macro close-up with extreme detail and shallow depth of field",
         "极近距离的微距特写", "焦点范围极窄，焦外要有柔和过渡。"),
        ("全身远景", "full-body wide shot", "full-body wide shot placing the figure within the environment",
         "容纳全身与环境的远景", "人物占比要小到能读出环境关系。"),
        ("荷兰角倾斜", "dutch angle tilt", "dutch angle with a tilted horizon creating unease",
         "倾斜地平线的荷兰角", "倾斜服务于不安感，角度不宜过大以免失真。"),
        ("第一人称视角", "first-person POV", "first-person point of view with hands or foreground framing the scene",
         "以主体视角观看", "前景遮挡要自然，视线方向即叙事方向。"),
    ],
    "色彩美学": [
        ("高饱和撞色", "high-saturation clashing colors", "high-saturation clashing colors, bold complementary accents",
         "高饱和度的强撞色", "撞色要有主次，面积比例决定是否刺眼。"),
        ("冷暖对比", "warm-cool color contrast", "warm and cool color contrast splitting the scene",
         "冷暖色域的对立", "冷暖分区对应光源与情绪，交界处要自然过渡。"),
        ("单色克制", "restrained monochrome palette", "restrained monochrome palette with a single accent hue",
         "单色调加一点强调色", "同色系靠明度拉开层次，强调色只用于焦点。"),
        ("霓虹青紫", "neon cyan and magenta", "neon cyan and magenta lighting washing over surfaces",
         "青紫霓虹的夜色调", "青紫作为环境光，人物肤色需保留可辨识度。"),
        ("互补色碰撞", "complementary color collision", "complementary color collision with vibrating edges",
         "互补色并置产生的振动感", "互补色接触面积要小，避免视觉疲劳。"),
        ("低饱和灰调", "desaturated muted tones", "desaturated muted tones with soft film-like contrast",
         "低饱和的灰调影像", "低饱和不等于灰暗，需保留中间调的细节。"),
        ("明亮通透", "bright airy palette", "bright airy palette with luminous highlights and clean shadows",
         "明亮通透的高调色彩", "高光要通透不过曝，阴影保持干净。"),
    ],
    "光影": [
        ("硬光切割", "hard directional light", "hard directional light carving sharp shadows across forms",
         "硬朗的直射光与硬阴影", "阴影边缘要锐利，光源方向必须唯一。"),
        ("柔光包裹", "soft diffused lighting", "soft diffused lighting wrapping gently around the subject",
         "大面积柔光包裹主体", "柔光靠渐变塑造体积，避免画面发灰。"),
        ("轮廓光", "rim light", "strong rim light separating the subject from the background",
         "勾边轮廓光", "轮廓光只描边不照正面，背景需压暗。"),
        ("逆光剪影", "backlit silhouette", "backlit silhouette with glowing edge and dark interior",
         "逆光形成的剪影", "保留少量暗部细节，避免死黑一片。"),
        ("体积光", "volumetric light shafts", "volumetric light shafts cutting through haze",
         "可见光束的体积光", "光束需要介质（雾、尘）才能成立。"),
        ("丁达尔光", "Tyndall effect god rays", "Tyndall effect god rays falling through openings",
         "丁达尔效应上帝光", "光柱角度与开口位置必须对应。"),
        ("环境反射光", "environmental bounce light", "environmental bounce light tinting shadow areas",
         "环境反射带来的补光", "暗部色偏要与环境色一致，不可随意加色。"),
        ("电影级布光", "cinematic three-point lighting", "cinematic three-point lighting with motivated key and fill",
         "电影级三点布光", "主光、辅光、轮廓光各有职责，避免平光。"),
    ],
    "材质与画面质感": [
        ("精细线条", "fine detailed linework", "fine detailed linework with consistent stroke weight",
         "精细而统一的线条", "线宽随形体变化但保持整体一致。"),
        ("照片级皮肤", "photorealistic skin texture", "photorealistic skin with visible pores and subsurface scattering",
         "真实皮肤的通透与微瑕疵", "毛孔与血色要有，但不能变成磨皮或脏污。"),
        ("厚涂笔触", "thick impasto brushstrokes", "thick impasto brushstrokes with visible paint ridges",
         "厚涂堆叠的颜料笔触", "笔触方向跟随形体，避免机械平铺。"),
        ("锐利细节", "razor-sharp micro detail", "razor-sharp micro detail in focal areas",
         "焦点区域的极致细节", "细节集中在视觉焦点，焦外自然衰减。"),
        ("复杂环境细节", "dense environmental detail", "dense environmental detail with layered props and wear",
         "信息量大的环境细节", "细节需有主次，避免全画面同强度。"),
        ("磨砂颗粒感", "fine film grain", "fine film grain with subtle halation",
         "胶片颗粒与轻微光晕", "颗粒均匀分布，暗部略强于亮部。"),
        ("玻璃与金属反射", "glass and metal reflections", "physically plausible glass and metal reflections",
         "玻璃与金属的反射质感", "反射内容要与环境一致，金属粗糙度决定清晰度。"),
        ("织物褶皱", "detailed fabric folds", "detailed fabric folds reacting to gravity and tension",
         "真实受力下的织物褶皱", "褶皱由支撑点与重力决定，避免随机乱画。"),
    ],
    "排版与平面设计": [
        ("商业海报", "commercial poster layout", "commercial poster layout with strong headline hierarchy",
         "商业广告海报版式", "标题、主体、辅助信息三级层次必须清楚。"),
        ("瑞士国际主义排版", "Swiss international typographic style", "Swiss international typographic style with strict grid and sans-serif type",
         "瑞士国际主义网格排版", "网格对齐优先，字体只用无衬线，留白均质。"),
        ("几何构成", "geometric composition", "geometric composition built from precise shapes",
         "几何形体构成的画面", "形状之间要有比例关系，避免随意摆放。"),
        ("编辑式版式", "editorial magazine layout", "editorial magazine layout with asymmetric columns and captions",
         "杂志编辑式版式", "栏宽与图文关系要像真实刊物，不要只放几个字。"),
        ("艺术字体", "expressive display typography", "expressive display typography integrated into the composition",
         "作为视觉主体的艺术字体", "字体形态要与画面气质统一，避免字体贴图感。"),
        ("网格系统", "strict grid system", "strict modular grid organizing all elements",
         "严格模数网格", "所有元素落在网格线上，允许少量刻意破格。"),
        ("拼贴海报", "cut-out collage poster", "cut-out collage poster with torn paper edges and halftone dots",
         "剪纸拼贴风格海报", "边缘要有真实撕纸与网点印刷痕迹。"),
    ],
    "反向及排除标签": [
        ("低质量伪影", "low quality artifacts", "low quality, jpeg artifacts, blurry edges",
         "常见压缩与低质伪影", "只放进反向提示词，避免正向着色被污染。"),
        ("多余手指", "extra fingers", "extra fingers, deformed hands",
         "手部结构错误", "反向使用，正向外不要出现。"),
        ("面部畸变", "distorted face", "distorted face, asymmetrical eyes",
         "面部结构崩坏", "反向使用，保持五官对称与比例。"),
        ("文字水印", "text watermark", "text, watermark, signature, logo",
         "画面中的文字与水印", "反向使用，除非版面本身需要文字。"),
        ("过度锐化", "over-sharpened halos", "over-sharpened, harsh halos, crunchy detail",
         "锐化过度产生的白边", "反向使用，保留自然边缘过渡。"),
        ("塑料感皮肤", "plastic-looking skin", "plastic skin, waxy texture, doll-like face",
         "塑料蜡感的皮肤", "反向使用，正向需强调次表面散射。"),
        ("构图混乱", "cluttered composition", "cluttered composition, visual chaos, no focal point",
         "缺乏视觉中心的杂乱构图", "反向使用，正向先确定一个焦点。"),
        ("重复元素", "duplicated elements", "duplicated limbs, repeated faces, cloning artifacts",
         "重复出现的主体或肢体", "反向使用，正向控制主体数量。"),
        ("过曝高光", "blown-out highlights", "blown-out highlights, clipped whites",
         "高光溢出失去细节", "反向使用，正向控制高光滚降。"),
    ],
}


def _seed_into(c) -> None:
    """把种子分类/标签写入给定连接（只执行一次，调用方保证幂等）。"""
    ts = core.now()
    for i, (name, dmin, dmax, note) in enumerate(SEED_CATEGORIES):
        c.execute(
            "INSERT INTO insp_categories(name,order_no,draw_min,draw_max,note,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (name, i + 1, dmin, dmax, note, ts, ts))
        cid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
        for j, t in enumerate(SEED_TAGS.get(name, [])):
            cn, en, frag, meaning, guide = t[:5]
            c.execute(
                "INSERT INTO insp_tags(category_id,name_cn,name_en,fragment,meaning,guide,"
                "synonyms,excludes,tag_pairs,weight,fav,use_count,status_note,sort_no,"
                "hard_exclude,created_at,updated_at) VALUES(?,?,?,?,?,?,'[]','[]','[]',1.0,0,0,'',?,0,?,?)",
                (cid, cn, en, frag, meaning, guide, j + 1, ts, ts))


def ensure() -> None:
    """延迟建表 + 一次性种子（按 core.DB 实例记忆，测试换库后会自动重建）。"""
    key = (id(core.DB), getattr(core.DB, "path", None))
    if _READY.get("key") == key:
        return
    with _ENSURE_LOCK:
        if _READY.get("key") == key:
            return
        db = core.DB
        with db.lock, db.conn() as c:
            c.executescript(DDL)
            row = c.execute("SELECT value FROM insp_meta WHERE key='seeded'").fetchone()
            if not row:
                _seed_into(c)
                c.execute("INSERT OR REPLACE INTO insp_meta(key,value) VALUES('seeded',?)",
                          (json.dumps({"at": core.now(), "v": SEED_VERSION}, ensure_ascii=False),))
        _READY["key"] = key


# ================================================================= 通用工具
def _load_list(v) -> list:
    if v is None:
        return []
    if isinstance(v, list):
        return v
    if isinstance(v, (tuple, set)):
        return list(v)
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return []
        try:
            d = json.loads(s)
            return d if isinstance(d, list) else [d]
        except Exception:
            return [s]
    return [v]


def _dump_list(v) -> str:
    if v is None:
        return "[]"
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return "[]"
        try:
            d = json.loads(s)
            return json.dumps(d, ensure_ascii=False)
        except Exception:
            return json.dumps([s], ensure_ascii=False)
    return json.dumps(list(v) if not isinstance(v, dict) else v, ensure_ascii=False)


def _int(v, default: int = 0) -> int:
    try:
        return int(v)
    except Exception:
        return default


def _tag_out(r: dict) -> dict:
    d = dict(r)
    for k in ("synonyms", "excludes", "tag_pairs"):
        d[k] = _load_list(d.get(k))
    d["fav"] = 1 if d.get("fav") else 0
    d["hard_exclude"] = 1 if d.get("hard_exclude") else 0
    d["weight"] = float(d.get("weight") or 1.0)
    d["use_count"] = _int(d.get("use_count"))
    return d


def _cat_out(r: dict) -> dict:
    return {
        "id": _int(r.get("id")),
        "name": r.get("name") or "",
        "order_no": _int(r.get("order_no")),
        "draw_min": _int(r.get("draw_min"), 1),
        "draw_max": _int(r.get("draw_max"), 1),
        "note": r.get("note") or "",
    }


def _prompt_out(r: dict) -> dict:
    d = dict(r)
    d["tags"] = _load_list(d.get("tags"))
    d["tag_ids"] = [_int(x) for x in _load_list(d.get("tag_ids"))]
    d["fav"] = 1 if d.get("fav") else 0
    d["rating"] = _int(d.get("rating"))
    d["use_count"] = _int(d.get("use_count"))
    return d


def _recipe_out(r: dict) -> dict:
    try:
        data = json.loads(r.get("data") or "{}")
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {"id": _int(r.get("id")), "name": r.get("name") or "", "fav": 1 if r.get("fav") else 0,
            "data": data, "payload": data,
            "created_at": r.get("created_at"), "updated_at": r.get("updated_at")}


def _get_category(cid: int) -> dict:
    row = core.DB.q("SELECT * FROM insp_categories WHERE id=?", (cid,), one=True)
    if not row:
        raise HTTPException(404, detail="分类不存在")
    return row


def _get_tag(tid: int) -> dict:
    row = core.DB.q("SELECT * FROM insp_tags WHERE id=?", (tid,), one=True)
    if not row:
        raise HTTPException(404, detail="标签不存在")
    return row


# ================================================================= 目录
@router.get("/catalog")
def catalog():
    ensure()
    cats = core.DB.q("SELECT * FROM insp_categories ORDER BY order_no, id")
    tags = core.DB.q("SELECT * FROM insp_tags ORDER BY category_id, sort_no, id")
    n_recipes = core.DB.q("SELECT COUNT(*) AS n FROM insp_recipes", one=True)
    return {
        "ok": True,
        "categories": [_cat_out(c) for c in cats],
        "tags": [_tag_out(t) for t in tags],
        "counts": {"tags": len(tags), "categories": len(cats)},
        "recipes": _int((n_recipes or {}).get("n")),
    }


@router.get("/categories")
def categories():
    """分类与各自标签数：前端只取这个，不再为分类下拉拉全量标签。"""
    ensure()
    cats = core.DB.q(
        "SELECT c.*, (SELECT COUNT(*) FROM insp_tags t WHERE t.category_id=c.id) AS n"
        " FROM insp_categories c ORDER BY c.order_no, c.id")
    out = []
    for c in cats:
        d = _cat_out(c)
        d["count"] = _int(c.get("n"))
        out.append(d)
    return {"ok": True, "categories": out}


@router.get("/tags")
def tags(q: str = "", category: int = 0, fav: int = -1, limit: int = 60, offset: int = 0):
    """标签搜索：服务端筛选 + 相关性排序 + 分页，避免一次下发 8000 条。"""
    ensure()
    limit = max(1, min(_int(limit, 60), 200))
    offset = max(0, _int(offset))
    where, args = [], []
    if category:
        where.append("category_id=?")
        args.append(category)
    if fav >= 0:
        where.append("COALESCE(fav,0)=?")
        args.append(1 if fav else 0)
    sql = "SELECT * FROM insp_tags" + (" WHERE " + " AND ".join(where) if where else "")
    rows = [_tag_out(r) for r in core.DB.q(sql, tuple(args))]
    kw = (q or "").strip().lower()
    if kw:
        scored = []
        for t in rows:
            cn = str(t.get("name_cn") or "").lower()
            en = str(t.get("name_en") or "").lower()
            fr = str(t.get("fragment") or "").lower()
            if cn == kw or en == kw:
                score = 60
            elif cn.startswith(kw) or en.startswith(kw):
                score = 50
            elif fr.startswith(kw):
                score = 40
            elif kw in cn or kw in en:
                score = 30
            elif kw in fr:
                score = 20
            else:
                score = 0
            if score:
                scored.append((score, t))
        scored.sort(key=lambda x: (-x[0], _int(x[1].get("sort_no")), _int(x[1].get("id"))))
        items = [t for _, t in scored]
    else:
        items = sorted(rows, key=lambda t: (_int(t.get("sort_no")), _int(t.get("id"))))
    total = len(items)
    return {"ok": True, "total": total, "items": items[offset:offset + limit]}


@router.post("/lookup")
def lookup(payload: dict = Body(...)):
    """把中文标签名换成英文片段：先精确匹配中文名/英文名，再退化为包含匹配。"""
    ensure()
    terms = []
    for raw in (payload.get("terms") or [])[:60]:
        term = str(raw or "").strip()
        if term and term not in terms:
            terms.append(term)
    found = {}
    for term in terms:
        rows = core.DB.q(
            "SELECT * FROM insp_tags WHERE name_cn=? OR name_en=? COLLATE NOCASE "
            "ORDER BY sort_no, id LIMIT 1", (term, term))
        if not rows:
            rows = core.DB.q(
                "SELECT * FROM insp_tags WHERE name_cn LIKE ? OR name_en LIKE ? "
                "ORDER BY sort_no, id LIMIT 1", (f"%{term}%", f"%{term}%"))
        if rows:
            t = _tag_out(rows[0])
            found[term] = {"name_cn": t.get("name_cn"), "name_en": t.get("name_en"),
                           "fragment": t.get("fragment")}
    return {"ok": True, "map": found}


# ================================================================= 分类
@router.post("/categories")
def create_category(payload: dict = Body(...)):
    ensure()
    name = str(payload.get("name") or "").strip()
    if not name:
        raise HTTPException(400, detail="分类名称不能为空")
    if core.DB.q("SELECT id FROM insp_categories WHERE name=?", (name,), one=True):
        raise HTTPException(409, detail="同名分类已存在")
    mx = core.DB.q("SELECT COALESCE(MAX(order_no),0) AS m FROM insp_categories", one=True)
    order_no = _int(payload.get("order_no"), _int((mx or {}).get("m")) + 1)
    dmin = max(0, _int(payload.get("draw_min"), 1))
    dmax = max(0, _int(payload.get("draw_max"), 1))
    if dmax < dmin:
        dmax = dmin
    ts = core.now()
    cid = core.DB.x(
        "INSERT INTO insp_categories(name,order_no,draw_min,draw_max,note,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?,?)",
        (name, order_no, dmin, dmax, str(payload.get("note") or ""), ts, ts))
    return {"ok": True, "category": _cat_out(_get_category(cid))}


@router.patch("/categories/{cid}")
def update_category(cid: int, payload: dict = Body(...)):
    ensure()
    row = _get_category(cid)
    name = row["name"]
    if "name" in payload:
        name = str(payload.get("name") or "").strip()
        if not name:
            raise HTTPException(400, detail="分类名称不能为空")
    order_no = _int(payload.get("order_no"), _int(row.get("order_no")))
    dmin = max(0, _int(payload.get("draw_min"), _int(row.get("draw_min"), 1)))
    dmax = max(0, _int(payload.get("draw_max"), _int(row.get("draw_max"), 1)))
    if dmax < dmin:
        dmax = dmin
    note = str(payload.get("note") or "") if "note" in payload else (row.get("note") or "")
    core.DB.x("UPDATE insp_categories SET name=?,order_no=?,draw_min=?,draw_max=?,note=?,updated_at=? WHERE id=?",
              (name, order_no, dmin, dmax, note, core.now(), cid))
    return {"ok": True, "category": _cat_out(_get_category(cid))}


@router.delete("/categories/{cid}")
def delete_category(cid: int, move_to: Optional[int] = Query(None)):
    ensure()
    _get_category(cid)
    n = core.DB.q("SELECT COUNT(*) AS n FROM insp_tags WHERE category_id=?", (cid,), one=True)
    n = _int((n or {}).get("n"))
    if n and move_to is None:
        raise HTTPException(409, detail="该分类下仍有标签，请提供 move_to 指定迁移目标分类")
    if move_to is not None:
        if move_to == cid:
            raise HTTPException(400, detail="迁移目标不能是自身")
        _get_category(move_to)
        core.DB.x("UPDATE insp_tags SET category_id=?,updated_at=? WHERE category_id=?",
                  (move_to, core.now(), cid))
    core.DB.x("DELETE FROM insp_categories WHERE id=?", (cid,))
    return {"ok": True, "deleted": cid, "moved_tags": n if move_to is not None else 0}


# ================================================================= 标签
TAG_FIELDS = ("category_id", "name_cn", "name_en", "fragment", "meaning", "guide",
              "synonyms", "excludes", "tag_pairs", "weight", "status_note", "sort_no",
              "hard_exclude")


@router.post("/tags")
def create_tag(payload: dict = Body(...)):
    ensure()
    try:
        cid = int(payload.get("category_id"))
    except Exception:
        raise HTTPException(400, detail="category_id 必须是整数")
    _get_category(cid)
    name_cn = str(payload.get("name_cn") or "").strip()
    if not name_cn:
        raise HTTPException(400, detail="标签中文名称不能为空")
    mx = core.DB.q("SELECT COALESCE(MAX(sort_no),0) AS m FROM insp_tags WHERE category_id=?",
                   (cid,), one=True)
    sort_no = _int(payload.get("sort_no"), _int((mx or {}).get("m")) + 1)
    weight = payload.get("weight", 1.0)
    try:
        weight = float(weight)
    except Exception:
        weight = 1.0
    if weight <= 0:
        raise HTTPException(400, detail="权重必须大于 0")
    ts = core.now()
    tid = core.DB.x(
        "INSERT INTO insp_tags(category_id,name_cn,name_en,fragment,meaning,guide,"
        "synonyms,excludes,tag_pairs,weight,fav,use_count,status_note,sort_no,hard_exclude,"
        "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,0,0,?,?,?,?,?)",
        (cid, name_cn, str(payload.get("name_en") or ""), str(payload.get("fragment") or ""),
         str(payload.get("meaning") or ""), str(payload.get("guide") or ""),
         _dump_list(payload.get("synonyms")), _dump_list(payload.get("excludes")),
         _dump_list(payload.get("tag_pairs")), weight, str(payload.get("status_note") or ""),
         sort_no, 1 if payload.get("hard_exclude") else 0, ts, ts))
    return {"ok": True, "tag": _tag_out(_get_tag(tid))}


@router.patch("/tags/{tid}")
def update_tag(tid: int, payload: dict = Body(...)):
    ensure()
    row = _get_tag(tid)
    vals: dict[str, Any] = {}
    if "category_id" in payload:
        cid = _int(payload.get("category_id"))
        _get_category(cid)
        vals["category_id"] = cid
    if "name_cn" in payload:
        name_cn = str(payload.get("name_cn") or "").strip()
        if not name_cn:
            raise HTTPException(400, detail="标签中文名称不能为空")
        vals["name_cn"] = name_cn
    for k in ("name_en", "fragment", "meaning", "guide", "status_note"):
        if k in payload:
            vals[k] = str(payload.get(k) or "")
    for k in ("synonyms", "excludes", "tag_pairs"):
        if k in payload:
            vals[k] = _dump_list(payload.get(k))
    if "weight" in payload:
        try:
            w = float(payload.get("weight"))
        except Exception:
            raise HTTPException(400, detail="权重必须是数字")
        if w <= 0:
            raise HTTPException(400, detail="权重必须大于 0")
        vals["weight"] = w
    if "sort_no" in payload:
        vals["sort_no"] = _int(payload.get("sort_no"))
    if "hard_exclude" in payload:
        vals["hard_exclude"] = 1 if payload.get("hard_exclude") else 0
    if "fav" in payload:
        vals["fav"] = 1 if payload.get("fav") else 0
    if not vals:
        return {"ok": True, "tag": _tag_out(row)}
    sets = ",".join(f"{k}=?" for k in vals)
    args = list(vals.values()) + [core.now(), tid]
    core.DB.x(f"UPDATE insp_tags SET {sets},updated_at=? WHERE id=?", args)
    return {"ok": True, "tag": _tag_out(_get_tag(tid))}


@router.delete("/tags/{tid}")
def delete_tag(tid: int):
    ensure()
    _get_tag(tid)
    core.DB.x("DELETE FROM insp_tags WHERE id=?", (tid,))
    return {"ok": True, "deleted": tid}


@router.post("/tags/bulk_delete")
def bulk_delete_tags(payload: dict = Body(...)):
    ensure()
    ids = [_int(x) for x in _load_list(payload.get("ids"))]
    ids = [i for i in ids if i > 0]
    if not ids:
        raise HTTPException(400, detail="ids 不能为空")
    marks = ",".join("?" for _ in ids)
    have = core.DB.q(f"SELECT id FROM insp_tags WHERE id IN ({marks})", ids)
    core.DB.x(f"DELETE FROM insp_tags WHERE id IN ({marks})", ids)
    return {"ok": True, "deleted": [r["id"] for r in have], "count": len(have)}


@router.patch("/tags/{tid}/fav")
def set_tag_fav(tid: int, payload: dict = Body(...)):
    ensure()
    _get_tag(tid)
    fav = 1 if payload.get("fav") else 0
    core.DB.x("UPDATE insp_tags SET fav=?,updated_at=? WHERE id=?", (fav, core.now(), tid))
    return {"ok": True, "tag": _tag_out(_get_tag(tid))}


# ================================================================= 抽卡
def _recent_ids(n: int) -> set:
    if n <= 0:
        return set()
    rows = core.DB.q("SELECT picks FROM insp_draw_log ORDER BY id DESC LIMIT ?", (n,))
    out: set = set()
    for r in rows:
        try:
            for p in json.loads(r.get("picks") or "[]"):
                out.add(_int(p.get("tag_id")))
        except Exception:
            continue
    return out


def _effective_weight(tag: dict, recent: set) -> float:
    """基础权重 × 收藏加成 × 近期使用衰减；下限 0.01 保证仍可能被抽到。"""
    w = float(tag.get("weight") or 1.0)
    if tag.get("fav"):
        w *= 1.6
    if _int(tag["id"]) in recent:
        w *= 0.25
    return max(0.01, w)


def _weighted_sample(rng: random.Random, pool: list, weights: list, k: int) -> list:
    """按权重不放回抽样，结果对同一 rng 状态确定。"""
    pool = list(pool)
    ws = list(weights)
    out = []
    k = max(0, min(k, len(pool)))
    while pool and len(out) < k:
        total = sum(ws)
        if total <= 0:
            pick = rng.randrange(len(pool))
        else:
            r = rng.random() * total
            acc = 0.0
            pick = len(pool) - 1
            for i, w in enumerate(ws):
                acc += w
                if r <= acc:
                    pick = i
                    break
        out.append(pool.pop(pick))
        ws.pop(pick)
    return out


def _run_draw(payload: dict) -> dict:
    ensure()
    seed = payload.get("seed")
    try:
        seed_i = None if seed in (None, "") else int(seed)
    except Exception:
        raise HTTPException(400, detail="seed 必须是整数")
    if not seed_i:                       # 0 / 缺省 = 每次新种子（沿用现有工作台 0=随机的约定）
        seed = random.SystemRandom().randint(1, 2 ** 31 - 1)
    else:
        seed = seed_i

    exclude_recent = max(0, _int(payload.get("exclude_recent")))
    global_exclude = {_int(x) for x in _load_list(payload.get("exclude_tag_ids"))}
    raw_draws = payload.get("draws")
    if not isinstance(raw_draws, list) or not raw_draws:
        raise HTTPException(400, detail="draws 不能为空")

    rng = random.Random(seed)
    cats = {_int(c["id"]): c for c in core.DB.q("SELECT * FROM insp_categories")}
    tags = {_int(t["id"]): _tag_out(t) for t in core.DB.q("SELECT * FROM insp_tags")}
    recent = _recent_ids(exclude_recent)

    picks: list[dict] = []
    by_cat: dict[int, list[int]] = {}
    warnings: list[str] = []
    picked_ids: set[int] = set()          # 全局去重

    def add_pick(tag: dict, locked: bool) -> bool:
        tid = _int(tag["id"])
        if tid in picked_ids:
            if locked:
                for p in picks:
                    if p["tag_id"] == tid:
                        p["locked"] = True
            return False
        cid = _int(tag["category_id"])
        picked_ids.add(tid)
        by_cat.setdefault(cid, []).append(tid)
        picks.append({
            "category_id": cid,
            "category_name": (cats.get(cid) or {}).get("name") or "",
            "tag_id": tid,
            "name_cn": tag.get("name_cn") or "",
            "fragment": tag.get("fragment") or "",
            "locked": bool(locked),
        })
        return True

    for item in raw_draws:
        if not isinstance(item, dict):
            raise HTTPException(400, detail="draws 条目必须是对象")
        cid = _int(item.get("category_id"))
        if cid not in cats:
            raise HTTPException(404, detail=f"分类 {cid} 不存在")
        cat = cats[cid]
        mode = str(item.get("mode") or "random").lower()
        if mode not in ("fixed", "random", "off"):
            raise HTTPException(400, detail=f"分类「{cat['name']}」的 mode 必须是 fixed/random/off")

        # 1) 锁定标签：永远出现（即使该分类 off / 被排除），也不参与去重淘汰
        for lid in _load_list(item.get("locked_tag_ids")):
            tid = _int(lid)
            tag = tags.get(tid)
            if not tag:
                warnings.append(f"锁定标签 {tid} 不存在，已忽略")
                continue
            add_pick(tag, True)

        # 2) 该分类的候选池（排除指定标签）
        item_excl = {_int(x) for x in _load_list(item.get("excluded_tag_ids"))}
        candidates = []
        for t in tags.values():
            if _int(t["category_id"]) != cid:
                continue
            tid = _int(t["id"])
            if tid in picked_ids:
                continue
            if tid in global_exclude or tid in item_excl:
                continue
            candidates.append(t)
        candidates.sort(key=lambda t: (_int(t.get("sort_no")), _int(t["id"])))

        if mode == "off":
            continue

        if mode == "fixed":
            fixed = [_int(x) for x in _load_list(item.get("fixed_tag_ids"))]
            if not fixed:
                warnings.append(f"分类「{cat['name']}」为固定模式但未指定 fixed_tag_ids")
            for tid in fixed:
                tag = tags.get(tid)
                if not tag:
                    warnings.append(f"固定标签 {tid} 不存在，已忽略")
                    continue
                if _int(tag["category_id"]) != cid:
                    warnings.append(f"固定标签 {tid} 不属于分类「{cat['name']}」，已忽略")
                    continue
                if tid in global_exclude or tid in item_excl:
                    warnings.append(f"固定标签「{tag['name_cn']}」被排除，已跳过")
                    continue
                add_pick(tag, False)
            continue

        # 3) 随机模式：数量
        count = item.get("count")
        cmin = item.get("count_min")
        cmax = item.get("count_max")
        if count is not None:
            lo = hi = max(0, _int(count))
        elif cmin is not None or cmax is not None:
            lo = max(0, _int(cmin if cmin is not None else cmax))
            hi = max(0, _int(cmax if cmax is not None else cmin))
            if hi < lo:
                lo, hi = hi, lo
        else:
            lo = max(0, _int(cat.get("draw_min"), 1))
            hi = max(0, _int(cat.get("draw_max"), 1))
            if hi < lo:
                lo, hi = hi, lo
        want = lo if lo == hi else rng.randint(lo, hi)

        pool, weights = [], []
        for t in candidates:
            pool.append(t)
            weights.append(_effective_weight(t, recent))

        chosen = _weighted_sample(rng, pool, weights, want)
        if len(chosen) < want:
            warnings.append(f"分类「{cat['name']}」候选不足：需要 {want} 个，可用 {len(chosen)} 个")
        for t in chosen:
            add_pick(t, False)

    # 4) 互斥提示 / hard_exclude 处理（锁定标签永不删除）
    id_to_tag = {t["id"]: t for t in tags.values()}
    name_index: dict[str, int] = {}
    for t in tags.values():
        for nm in (t.get("name_cn"), t.get("name_en")):
            if nm:
                name_index[str(nm).strip().lower()] = _int(t["id"])

    def resolve_ref(ref) -> Optional[int]:
        if isinstance(ref, int):
            return ref if ref in id_to_tag else None
        s = str(ref).strip()
        if s.isdigit():
            return int(s) if int(s) in id_to_tag else None
        return name_index.get(s.lower())

    dropped: set[int] = set()
    checked: set[tuple] = set()
    for p in list(picks):
        a = id_to_tag.get(p["tag_id"])
        if not a:
            continue
        for ref in a.get("excludes") or []:
            bid = resolve_ref(ref)
            if not bid or bid == p["tag_id"]:
                continue
            if bid not in picked_ids or (p["tag_id"], bid) in checked:
                continue
            checked.add((p["tag_id"], bid))
            b = id_to_tag.get(bid) or {}
            if a.get("hard_exclude"):
                bp = next((x for x in picks if x["tag_id"] == bid), None)
                if bp and bp["locked"]:
                    warnings.append(f"「{a['name_cn']}」排斥「{b.get('name_cn', bid)}」，但对方已锁定，已保留")
                elif bp:
                    dropped.add(bid)
                    warnings.append(f"「{a['name_cn']}」硬排斥「{b.get('name_cn', bid)}」，已从结果移除")
            else:
                warnings.append(f"「{a['name_cn']}」与「{b.get('name_cn', bid)}」存在互斥，请自行确认")

    if dropped:
        picks = [p for p in picks if p["tag_id"] not in dropped]
        picked_ids -= dropped
        for cid in list(by_cat.keys()):
            by_cat[cid] = [t for t in by_cat[cid] if t not in dropped]
            if not by_cat[cid]:
                by_cat.pop(cid)

    # 5) 记录使用次数 + 抽卡日志
    ts = core.now()
    for tid in sorted(picked_ids):
        core.DB.x("UPDATE insp_tags SET use_count=use_count+1,last_used_at=? WHERE id=?", (ts, tid))
    core.DB.x("INSERT INTO insp_draw_log(seed,exclude_recent,draws,picks,by_category,warnings,created_at)"
              " VALUES(?,?,?,?,?,?,?)",
              (seed, exclude_recent, json.dumps(raw_draws, ensure_ascii=False),
               json.dumps(picks, ensure_ascii=False),
               json.dumps({str(k): v for k, v in by_cat.items()}, ensure_ascii=False),
               json.dumps(warnings, ensure_ascii=False), ts))

    return {"ok": True, "seed": seed, "picks": picks,
            "by_category": {str(k): v for k, v in by_cat.items()},
            "warnings": warnings}


@router.post("/draw")
def draw(payload: dict = Body(...)):
    return _run_draw(payload)


@router.post("/draw/category")
def draw_category(payload: dict = Body(...)):
    ensure()
    cid = _int(payload.get("category_id"))
    cat = _get_category(cid)
    item = dict(payload)
    item["category_id"] = cid
    item.setdefault("mode", "random")
    res = _run_draw({"seed": payload.get("seed"), "exclude_recent": payload.get("exclude_recent"),
                     "exclude_tag_ids": payload.get("exclude_tag_ids"), "draws": [item]})
    return {"ok": True, "seed": res["seed"], "category_id": cid,
            "category_name": cat["name"], "picks": res["picks"],
            "by_category": res["by_category"], "warnings": res["warnings"]}


# ================================================================= 配方
@router.get("/recipes")
def list_recipes():
    ensure()
    rows = core.DB.q("SELECT * FROM insp_recipes ORDER BY fav DESC, id DESC")
    items = [_recipe_out(r) for r in rows]
    return {"ok": True, "items": items, "recipes": items, "total": len(items)}


@router.post("/recipes")
def create_recipe(payload: dict = Body(...)):
    ensure()
    name = str(payload.get("name") or "").strip()
    if not name:
        raise HTTPException(400, detail="配方名称不能为空")
    if isinstance(payload.get("payload"), (dict, list)):
        data = payload["payload"]
    elif payload.get("data") is not None:
        data = payload.get("data")
    else:
        data = {k: v for k, v in payload.items() if k not in ("name", "fav", "payload")}
    ts = core.now()
    rid = core.DB.x("INSERT INTO insp_recipes(name,fav,data,created_at,updated_at) VALUES(?,?,?,?,?)",
                    (name, 1 if payload.get("fav") else 0,
                     json.dumps(data, ensure_ascii=False), ts, ts))
    row = core.DB.q("SELECT * FROM insp_recipes WHERE id=?", (rid,), one=True)
    return {"ok": True, "recipe": _recipe_out(row)}


@router.patch("/recipes/{rid}")
def update_recipe(rid: int, payload: dict = Body(...)):
    ensure()
    row = core.DB.q("SELECT * FROM insp_recipes WHERE id=?", (rid,), one=True)
    if not row:
        raise HTTPException(404, detail="配方不存在")
    name = row["name"]
    if "name" in payload:
        name = str(payload.get("name") or "").strip()
        if not name:
            raise HTTPException(400, detail="配方名称不能为空")
    fav = (1 if payload.get("fav") else 0) if "fav" in payload else (1 if row.get("fav") else 0)
    if "payload" in payload:
        data = json.dumps(payload.get("payload"), ensure_ascii=False)
    elif "data" in payload:
        data = json.dumps(payload.get("data"), ensure_ascii=False)
    else:
        data = row.get("data") or "{}"
    core.DB.x("UPDATE insp_recipes SET name=?,fav=?,data=?,updated_at=? WHERE id=?",
              (name, fav, data, core.now(), rid))
    row = core.DB.q("SELECT * FROM insp_recipes WHERE id=?", (rid,), one=True)
    return {"ok": True, "recipe": _recipe_out(row)}


@router.delete("/recipes/{rid}")
def delete_recipe(rid: int):
    ensure()
    row = core.DB.q("SELECT * FROM insp_recipes WHERE id=?", (rid,), one=True)
    if not row:
        raise HTTPException(404, detail="配方不存在")
    core.DB.x("DELETE FROM insp_recipes WHERE id=?", (rid,))
    return {"ok": True, "deleted": rid}


@router.post("/recipes/{rid}/duplicate")
def duplicate_recipe(rid: int):
    ensure()
    row = core.DB.q("SELECT * FROM insp_recipes WHERE id=?", (rid,), one=True)
    if not row:
        raise HTTPException(404, detail="配方不存在")
    ts = core.now()
    nid = core.DB.x("INSERT INTO insp_recipes(name,fav,data,created_at,updated_at) VALUES(?,0,?,?,?)",
                    (f"{row['name']} 副本", row.get("data") or "{}", ts, ts))
    row = core.DB.q("SELECT * FROM insp_recipes WHERE id=?", (nid,), one=True)
    return {"ok": True, "recipe": _recipe_out(row)}


@router.get("/recipes/{rid}/export")
def export_recipe(rid: int):
    ensure()
    row = core.DB.q("SELECT * FROM insp_recipes WHERE id=?", (rid,), one=True)
    if not row:
        raise HTTPException(404, detail="配方不存在")
    body = json.dumps({"kind": "krea-inspiration-recipe", "version": 1,
                       "recipe": _recipe_out(row)}, ensure_ascii=False, indent=2)
    return PlainTextResponse(body, media_type="application/json; charset=utf-8",
                             headers={"Content-Disposition": 'attachment; filename="inspiration-recipe.json"'})


@router.post("/recipes/import")
def import_recipe(payload: dict = Body(...)):
    ensure()
    obj = payload
    if isinstance(payload.get("text"), str):
        try:
            obj = json.loads(payload["text"])
        except Exception as e:
            raise HTTPException(400, detail=f"配方 JSON 解析失败：{e}")
    if isinstance(payload.get("data"), dict) and "recipe" not in payload:
        obj = payload.get("data")
    recipe = obj.get("recipe") if isinstance(obj, dict) and isinstance(obj.get("recipe"), dict) else obj
    if not isinstance(recipe, dict):
        raise HTTPException(400, detail="导入内容不是合法的配方对象")
    name = str(recipe.get("name") or payload.get("name") or "").strip()
    if not name:
        raise HTTPException(400, detail="导入内容缺少配方名称")
    data = recipe.get("data") if isinstance(recipe.get("data"), dict) else {}
    ts = core.now()
    rid = core.DB.x("INSERT INTO insp_recipes(name,fav,data,created_at,updated_at) VALUES(?,?,?,?,?)",
                    (name, 1 if recipe.get("fav") else 0, json.dumps(data, ensure_ascii=False), ts, ts))
    row = core.DB.q("SELECT * FROM insp_recipes WHERE id=?", (rid,), one=True)
    return {"ok": True, "recipe": _recipe_out(row)}


# ================================================================= 提示词资产
def _prompt_filter(q: str = "", fav: Optional[str] = None, tag_id: Optional[int] = None) -> list:
    rows = core.DB.q("SELECT * FROM insp_prompts ORDER BY fav DESC, id DESC")
    out = []
    kw = q.strip().lower()
    fav_flag = None
    if fav is not None:
        fav_flag = str(fav).lower() in ("1", "true", "yes", "on")
    for r in rows:
        d = _prompt_out(r)
        if kw:
            hay = " ".join([str(d.get("title") or ""), str(d.get("concept") or ""),
                            str(d.get("prompt") or ""), " ".join(str(x) for x in d.get("tags") or [])]).lower()
            if kw not in hay:
                continue
        if fav_flag is not None and bool(d.get("fav")) != fav_flag:
            continue
        if tag_id is not None and _int(tag_id) not in d.get("tag_ids", []):
            continue
        out.append(d)
    return out


@router.get("/prompts")
def list_prompts(q: str = Query(""), fav: Optional[str] = Query(None),
                 tag_id: Optional[int] = Query(None), limit: int = Query(50, ge=1, le=500),
                 offset: int = Query(0, ge=0)):
    ensure()
    items = _prompt_filter(q, fav, tag_id)
    return {"ok": True, "total": len(items), "items": items[offset:offset + limit],
            "limit": limit, "offset": offset}


@router.post("/prompts")
def create_prompt(payload: dict = Body(...)):
    ensure()
    prompt = str(payload.get("prompt") or "").strip()
    if not prompt:
        raise HTTPException(400, detail="提示词正文不能为空")
    ts = core.now()
    pid = core.DB.x(
        "INSERT INTO insp_prompts(title,concept,prompt,negative,tags,tag_ids,fav,rating,"
        "use_count,last_used_at,source,recipe_id,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?,?,?,0,NULL,?,?,?,?)",
        (str(payload.get("title") or ""), str(payload.get("concept") or ""), prompt,
         str(payload.get("negative") or ""), _dump_list(payload.get("tags")),
         _dump_list([_int(x) for x in _load_list(payload.get("tag_ids"))]),
         1 if payload.get("fav") else 0, max(0, min(5, _int(payload.get("rating")))),
         str(payload.get("source") or "manual"),
         _int(payload.get("recipe_id")) if payload.get("recipe_id") else None, ts, ts))
    row = core.DB.q("SELECT * FROM insp_prompts WHERE id=?", (pid,), one=True)
    return {"ok": True, "prompt": _prompt_out(row)}


@router.patch("/prompts/{pid}")
def update_prompt(pid: int, payload: dict = Body(...)):
    ensure()
    row = core.DB.q("SELECT * FROM insp_prompts WHERE id=?", (pid,), one=True)
    if not row:
        raise HTTPException(404, detail="提示词不存在")
    vals: dict[str, Any] = {}
    for k in ("title", "concept", "negative", "source"):
        if k in payload:
            vals[k] = str(payload.get(k) or "")
    if "prompt" in payload:
        prompt = str(payload.get("prompt") or "").strip()
        if not prompt:
            raise HTTPException(400, detail="提示词正文不能为空")
        vals["prompt"] = prompt
    for k in ("tags", "tag_ids"):
        if k in payload:
            v = _load_list(payload.get(k))
            vals[k] = _dump_list([_int(x) for x in v]) if k == "tag_ids" else _dump_list(v)
    if "fav" in payload:
        vals["fav"] = 1 if payload.get("fav") else 0
    if "rating" in payload:
        vals["rating"] = max(0, min(5, _int(payload.get("rating"))))
    if "recipe_id" in payload:
        vals["recipe_id"] = _int(payload.get("recipe_id")) or None
    if not vals:
        return {"ok": True, "prompt": _prompt_out(row)}
    sets = ",".join(f"{k}=?" for k in vals)
    core.DB.x(f"UPDATE insp_prompts SET {sets},updated_at=? WHERE id=?",
              list(vals.values()) + [core.now(), pid])
    row = core.DB.q("SELECT * FROM insp_prompts WHERE id=?", (pid,), one=True)
    return {"ok": True, "prompt": _prompt_out(row)}


@router.delete("/prompts/{pid}")
def delete_prompt(pid: int):
    ensure()
    row = core.DB.q("SELECT id FROM insp_prompts WHERE id=?", (pid,), one=True)
    if not row:
        raise HTTPException(404, detail="提示词不存在")
    core.DB.x("DELETE FROM insp_prompts WHERE id=?", (pid,))
    return {"ok": True, "deleted": pid}


@router.post("/prompts/{pid}/use")
def use_prompt(pid: int):
    ensure()
    row = core.DB.q("SELECT * FROM insp_prompts WHERE id=?", (pid,), one=True)
    if not row:
        raise HTTPException(404, detail="提示词不存在")
    core.DB.x("UPDATE insp_prompts SET use_count=use_count+1,last_used_at=?,updated_at=? WHERE id=?",
              (core.now(), core.now(), pid))
    row = core.DB.q("SELECT * FROM insp_prompts WHERE id=?", (pid,), one=True)
    return {"ok": True, "prompt": _prompt_out(row)}


CSV_COLUMNS = ["id", "title", "concept", "prompt", "negative", "tags", "fav", "rating",
               "use_count", "created_at"]


@router.get("/prompts/export")
def export_prompts(format: str = Query("json")):
    ensure()
    fmt = (format or "json").lower()
    rows = [_prompt_out(r) for r in core.DB.q("SELECT * FROM insp_prompts ORDER BY id")]
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            d = dict(r)
            d["tags"] = ",".join(str(x) for x in (r.get("tags") or []))
            w.writerow(d)
        body, media = buf.getvalue(), "text/csv; charset=utf-8"
        fname = "inspiration-prompts.csv"
    elif fmt == "txt":
        parts = []
        for r in rows:
            block = [r.get("title") or f"提示词 {r['id']}"]
            if r.get("concept"):
                block.append(f"概念：{r['concept']}")
            block.append(r.get("prompt") or "")
            if r.get("negative"):
                block.append(f"负向：{r['negative']}")
            parts.append("\n".join(block))
        body, media = "\n\n".join(parts), "text/plain; charset=utf-8"
        fname = "inspiration-prompts.txt"
    elif fmt == "json":
        body = json.dumps(rows, ensure_ascii=False, indent=2)
        media = "application/json; charset=utf-8"
        fname = "inspiration-prompts.json"
    else:
        raise HTTPException(400, detail="format 仅支持 json/csv/txt")
    return PlainTextResponse(body, media_type=media,
                             headers={"Content-Disposition": f'attachment; filename="{fname}"'})


def _parse_txt(text: str) -> list[dict]:
    blocks = [b.strip() for b in text.replace("\r\n", "\n").split("\n\n") if b.strip()]
    out = []
    for b in blocks:
        title, neg, prompt_lines = "", "", []
        for line in b.split("\n"):
            s = line.strip()
            if not s:
                continue
            low = s.lower()
            if low.startswith(("标题:", "标题：")) or low.startswith(("title:", "# ")):
                title = s.split(":", 1)[-1].split("：", 1)[-1].strip() if (":" in s or "：" in s) else s[2:].strip()
            elif low.startswith(("负向:", "负向：", "反向:", "反向：", "negative:")):
                neg = s.split(":", 1)[-1].split("：", 1)[-1].strip()
            elif low.startswith(("概念:", "概念：", "concept:")):
                continue
            else:
                prompt_lines.append(s)
        prompt = " ".join(prompt_lines).strip()
        if prompt:
            out.append({"title": title, "negative": neg, "prompt": prompt})
    return out


@router.post("/prompts/import")
def import_prompts(payload: dict = Body(...)):
    ensure()
    fmt = str(payload.get("format") or "json").lower()
    text = str(payload.get("text") or "")
    if not text.strip():
        raise HTTPException(400, detail="导入文本不能为空")
    items: list[dict] = []
    try:
        if fmt == "json":
            d = json.loads(text)
            if isinstance(d, dict) and isinstance(d.get("items"), list):
                d = d["items"]
            if isinstance(d, dict):
                d = [d]
            if not isinstance(d, list):
                raise ValueError("JSON 必须是数组")
            for it in d:
                if isinstance(it, str):
                    items.append({"prompt": it})
                elif isinstance(it, dict):
                    items.append(it)
        elif fmt == "csv":
            for row in csv.DictReader(io.StringIO(text)):
                items.append(row)
        elif fmt == "txt":
            items = _parse_txt(text)
        else:
            raise HTTPException(400, detail="format 仅支持 json/csv/txt")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, detail=f"导入内容解析失败：{e}")

    existing = {str(r.get("prompt") or "").strip() for r in core.DB.q("SELECT prompt FROM insp_prompts")}
    imported, skipped = 0, 0
    ts = core.now()
    rows = []
    for it in items:
        prompt = str(it.get("prompt") or "").strip()
        if not prompt or prompt in existing:
            skipped += 1
            continue
        existing.add(prompt)
        tag_ids = [_int(x) for x in _load_list(it.get("tag_ids"))]
        tags = _load_list(it.get("tags"))
        rows.append((str(it.get("title") or ""), str(it.get("concept") or ""), prompt,
                     str(it.get("negative") or ""), _dump_list(tags), _dump_list(tag_ids),
                     1 if str(it.get("fav") or "").lower() in ("1", "true", "yes") else 0,
                     max(0, min(5, _int(it.get("rating")))), str(it.get("source") or "import"),
                     ts, ts))
        imported += 1
    if rows:
        core.DB.many(
            "INSERT INTO insp_prompts(title,concept,prompt,negative,tags,tag_ids,fav,rating,"
            "use_count,last_used_at,source,recipe_id,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,0,NULL,?,NULL,?,?)", rows)
    return {"ok": True, "imported": imported, "skipped": skipped, "total": len(items)}


# ================================================================= 推荐
@router.get("/recommendations")
def recommendations(limit: int = Query(10, ge=1, le=50)):
    ensure()
    imgs = core.DB.q(
        "SELECT id,prompt,loras,rating,fav,path,created_at FROM images "
        "WHERE COALESCE(rating,0)>=4 OR COALESCE(fav,0)=1 ORDER BY id DESC LIMIT 300")
    if not imgs:
        return {"ok": True, "items": [], "prompts": [], "loras": [],
                "reason": "暂无 rating>=4 或已收藏的作品，无法统计个人偏好"}
    prompts = core.DB.q("SELECT id,title,prompt,tag_ids,rating,fav FROM insp_prompts")
    by_prompt = {}
    for p in prompts:
        key = str(p.get("prompt") or "").strip()
        if key:
            by_prompt.setdefault(key, p)

    tag_counts: dict[int, int] = {}
    lora_counts: dict[str, int] = {}
    matched_prompts: list[dict] = []
    for im in imgs:
        p = by_prompt.get(str(im.get("prompt") or "").strip())
        if p:
            for tid in _load_list(p.get("tag_ids")):
                tid = _int(tid)
                if tid:
                    tag_counts[tid] = tag_counts.get(tid, 0) + 1
            matched_prompts.append({"image_id": im["id"], "prompt_id": p["id"],
                                    "title": p.get("title") or "",
                                    "prompt": im.get("prompt") or "",
                                    "rating": _int(im.get("rating")),
                                    "fav": 1 if im.get("fav") else 0})
        try:
            loras = json.loads(im.get("loras") or "[]")
        except Exception:
            loras = []
        if isinstance(loras, list):
            for name in loras:
                if isinstance(name, dict):
                    name = name.get("name") or name.get("file") or ""
                name = str(name or "").strip()
                if name:
                    lora_counts[name] = lora_counts.get(name, 0) + 1

    tags = {_int(t["id"]): t for t in core.DB.q("SELECT * FROM insp_tags")}
    items = []
    for tid, cnt in sorted(tag_counts.items(), key=lambda kv: (-kv[1], kv[0])):
        t = tags.get(tid)
        if not t:
            continue
        items.append({"tag_id": tid, "name_cn": t.get("name_cn") or "",
                      "fragment": t.get("fragment") or "",
                      "category_id": _int(t.get("category_id")), "count": cnt})
        if len(items) >= limit:
            break
    loras = [{"name": n, "count": c} for n, c in
             sorted(lora_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]]
    matched_prompts = matched_prompts[:limit]
    reason = ""
    if not items:
        reason = "高星作品未关联到提示词资产中的标签，暂时无法给出标签建议"
    return {"ok": True, "items": items, "prompts": matched_prompts, "loras": loras,
            "sampled_images": len(imgs), "reason": reason}


# ================================================================= 备份 / 恢复
BACKUP_TABLES = {
    "insp_categories": ["id", "name", "order_no", "draw_min", "draw_max", "note",
                        "created_at", "updated_at"],
    "insp_tags": ["id", "category_id", "name_cn", "name_en", "fragment", "meaning", "guide",
                  "synonyms", "excludes", "tag_pairs", "weight", "fav", "use_count",
                  "last_used_at", "status_note", "sort_no", "hard_exclude",
                  "created_at", "updated_at"],
    "insp_recipes": ["id", "name", "fav", "data", "created_at", "updated_at"],
    "insp_prompts": ["id", "title", "concept", "prompt", "negative", "tags", "tag_ids",
                     "fav", "rating", "use_count", "last_used_at", "source", "recipe_id",
                     "created_at", "updated_at"],
    "insp_draw_log": ["id", "seed", "exclude_recent", "draws", "picks", "by_category",
                      "warnings", "created_at"],
    "insp_meta": ["key", "value"],
}


def _dump_tables() -> dict:
    out = {}
    for t, cols in BACKUP_TABLES.items():
        out[t] = core.DB.q(f"SELECT {','.join(cols)} FROM {t}")
    return out


@router.get("/backup")
def backup():
    ensure()
    return {"ok": True, "app": "krea-studio", "kind": "inspiration-backup", "version": 1,
            "exported_at": core.now(), "tables": _dump_tables()}


def _insert_rows(c, table: str, cols: list[str], rows: list) -> int:
    marks = ",".join("?" for _ in cols)
    sql = f"INSERT OR REPLACE INTO {table}({','.join(cols)}) VALUES({marks})"
    n = 0
    for r in rows:
        if not isinstance(r, dict):
            continue
        c.execute(sql, [r.get(k) for k in cols])
        n += 1
    return n


@router.post("/restore")
def restore(payload: dict = Body(...)):
    ensure()
    mode = str(payload.get("mode") or "merge").lower()
    if mode not in ("merge", "replace"):
        raise HTTPException(400, detail="mode 仅支持 merge/replace")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise HTTPException(400, detail="data 必须是备份对象")
    tables = data.get("tables") if isinstance(data.get("tables"), dict) else data
    if not isinstance(tables, dict) or not any(k in tables for k in BACKUP_TABLES):
        raise HTTPException(400, detail="备份数据中没有任何 insp_ 表")

    snapshot = None
    if mode == "replace":
        snapshot = json.dumps(_dump_tables(), ensure_ascii=False)
    db = core.DB
    result = {}
    with db.lock, db.conn() as c:
        if mode == "replace":
            c.execute("INSERT INTO insp_backup(mode,payload,created_at) VALUES(?,?,?)",
                      ("pre-restore", snapshot, core.now()))
            for t in ("insp_prompts", "insp_recipes", "insp_tags", "insp_categories",
                      "insp_draw_log"):
                c.execute(f"DELETE FROM {t}")
            c.execute("DELETE FROM insp_meta")
        for t, cols in BACKUP_TABLES.items():
            rows = tables.get(t)
            if isinstance(rows, list):
                result[t] = _insert_rows(c, t, cols, rows)
    if mode == "replace" and not tables.get("insp_meta"):
        # 恢复空库时保持 seeded，避免下次请求又插入一份种子
        core.DB.x("INSERT OR REPLACE INTO insp_meta(key,value) VALUES('seeded',?)",
                  (json.dumps({"at": core.now(), "v": SEED_VERSION, "restored": True}),))
    return {"ok": True, "mode": mode, "restored": result,
            "snapshot_saved": mode == "replace"}
