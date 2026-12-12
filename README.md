# Studio

**krea2工作台** · 本地 AI 图像批量生产工作台
作者：41best

![tests](https://github.com/az4325899/k2-workbench/actions/workflows/tests.yml/badge.svg)
![license](https://img.shields.io/badge/license-MIT-blue)  
个人用ai搓的工作台，应群友要求放出来开源使用  
本地 AI 图像批量生产工作台：围绕 ComfyUI 做「提示词入库 → 参数冻结 → 顺序排队 → 自动保存 → 作品管理」。
任务、参数、作品都存在本地 SQLite 里，关浏览器、刷新、重启服务都不会丢；每张图入队时冻结完整参数，事后可复现。

> Windows 优先（当前版本在 Windows 10 + Python 3.13 + 8GB 显卡上验证）。Linux/macOS 可跑后端与前端，但「打开目录」和 ComfyUI 启动器依赖 Windows 行为。

---

## 最新版本 v2.3.0

本次为界面与操作流程重构，出图、冻结与保存逻辑保持不变，已有任务、作品和数据库结构无需迁移。

- **信息架构**：顶栏直接切换生成批次，提供命令搜索（`Ctrl K`）和快捷键入口；左侧导航折叠时保留文字，按使用频率重排。
- **创作工作台**：右侧参数拆成 **采样 / 尺寸 / LoRA / 模型** 四个分区，点分区直接跳转，生成按钮常驻底部；画布滚轮以鼠标位置缩放，数值框点击即选中，改动精确到个位。
- **批量导入**：改为左右双栏，左侧编辑原文与解析预览，右侧调整出图参数，两边独立滚动；新增 **采样步数（仅本次导入）**，1–80 步，写入任务覆盖，不影响批次默认值与二段步数；LoRA 预设支持搜索、仅看已选。
- **任务中心**：行内只保留高频操作，其余收进「详情与操作」（含改提示词、重新冻结、删除）；状态筛选收成主筛选 + 更多状态；虚拟滚动改按真实行高定位，缩放与三档密度下都能滚到末行。
- **作品画廊**：布局选项收进「布局设置」，大图查看器增加「复用此图」；筛选栏可换行，不再横向滚动。
- **模型中心 / 词库 / 矩阵**：本地资产优先展示，筛选按容器宽度自动换行，离线搜索失败有明确恢复入口；提示词可一键送到工作台；矩阵页左侧配变量、右侧实时预览实验排列。
- **系统设置**：七个分类分栏，外观设置带字体样例；深色主题改为中性深灰，主按钮使用 `#D2F578`，七套主题全部保留。

从 [GitHub Releases](https://github.com/az4325899/k2-workbench/releases) 下载带 `dist/` 的发行 ZIP，更新后重启 Studio 以加载后端改动，再刷新页面。

## 功能

**生产**

- 单条提示词直接生成，或批量导入（支持 `001 · 名称` / Markdown 标题 / 中英字段），自动去重、统一前后缀、一对多出图。批量导入可为本次任务单独指定 CFG、采样步数、二次采样、原生分辨率、画幅比例与最终长边，其余沿用批次设置。
- 提示词语法：`{红|蓝}` 随机分支、`__name__` 通配符（`data/wildcards/name.txt`，每行一条），权重 `(word:1.2)` 原样交给 ComfyUI；「中→标签」把提示词里的中文名换成英文片段。
- 中断当前任务不再丢单：中断后自动放回待生成队列，重新开始即按原快照重跑。
- 保存与下一张提交重叠：落盘与缩略图在独立保存线程，GPU 侧立刻开始下一张（单卡同一时间仍只跑一张）。
- 任务表虚拟滚动：单批次上千条只渲染可视行，滚动不卡顿。
- 创作工作台三栏布局：左侧只放提示词与创作工具，中央是同比例大图与显式复用动作，右侧是唯一参数与生成入口；参数按采样、尺寸、LoRA、模型分区切换，生成与批量操作固定在右侧底部；左右栏可拖动、可折叠，中央可最大化。
- 队列由后端单 worker 顺序执行，可暂停 / 继续 / 停止；断电或重启后按 `prompt_id` 对账，区分「已完成未落盘」与「失败」，可一键重试、只补存不重跑 GPU。
- 参数三层继承（全局 → 批次 → 单任务），入队即冻结快照；改设置不影响已提交任务。
- LoRA 三种挂载：固定列表、随机（全部 / 分类 / **按类型分组**）、不使用。分组模式可给每类单独配成员与抽取数量，例如「画师画风 2–3 个 + 角色 1 个」，组间严格不串池。
- 尺寸：单阶段直出或二阶段重绘，支持 2/3/4 次采样与 2K（长边 2560）/ 4K（3840）固定输出；超过长边上限直接拒绝，不偷偷缩水。
- 采样预设：速度 / 均衡 / 画质。
- 任务中心默认列出所有批次（带所属批次列），可单独筛选某一批；批量操作按任务真实归属执行。

**作品**

- 画廊：筛选、布局、评分收藏、批量再生成、联系表、导出原图、回收站与撤销删除。
- 大图查看器：切图、缩略图条、收藏与星级、A/B 分割对比、参数与提示词差异、缩放平移。
- 原图写入完整 PNG `iTXt`（Studio 快照、ComfyUI 原始 prompt、正负提示词）；拖回 PNG 可还原参数，也识别 A1111 / ComfyUI / NovelAI。
- 「系统设置 → 界面外观 → 界面配色」提供 **专业深色（默认） / 现代浅色 / 暖白 / Fire Dark 橙 / Deep Purple 蓝 / Forest 深绿 / Dark Peach 桃**。配色即时切换，浏览器会记住选择。界面外观还可调整缩放、信息密度、提示词字号和字体。

**模型与素材**

- 模型资源中心：Civitai 搜索与后台下载、本地资产整理（按底模分目录、可撤销）、封面/样图/标签编辑、删除（保留文件或连同文件）。
- 标签与提示词库：分类与标签管理、提示词资产导入导出、创作配方。
- 可选 Danbooru 标签包：导入后面板可按分类/中文名/英文片段搜索，多选后一次性插入提示词（见下）。
- X/Y 矩阵实验室：CFG、步数、二段 denoise、Seed、比例、采样器、LoRA 权重任选两轴对照出图。

---

## 技术栈

| 层 | 实现 |
|---|---|
| 后端 | Python 3.13、FastAPI + uvicorn、SQLite（WAL） |
| 调度 | 单 worker 线程 + 状态机，SSE/轮询推送状态 |
| 前端 | Vue 3 + TypeScript + Vite，构建为静态文件由后端托管 |
| 出图 | ComfyUI HTTP API + 工作流 JSON（本仓库不包含模型与 LoRA 权重） |

---

## 快速开始

两种安装方式都需要 Python 3.11+（已验证 3.13）、正在运行的 ComfyUI，以及可用的底模、CLIP 和 VAE。默认配置指向 Krea 2 Turbo 系列，可在生成配置中更换。

- **发行 ZIP**已包含 `dist/`。解压后在包内运行 `pip install -r requirements.txt`，配置 ComfyUI 路径并运行 `start_studio.bat`。
- **源码安装**按下方命令构建前端。Vite 8 需要 Node 20.19+ 或 22.12+（已验证 22.23）。

```bash
git clone https://github.com/az4325899/k2-workbench.git studio
cd studio

python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt

cd web
npm ci
npm run build
cd ..

# Windows
set COMFY_DIR=E:\ai\ComfyUI
start_studio.bat

# 或直接启动
python -m uvicorn app:app --host 127.0.0.1 --port 8788
```

打开 `http://127.0.0.1:8788/`。首次启动会自动建库并写入种子标签；默认输出到 `../output/studio`。

---

## 配置（环境变量）

| 变量 | 默认 | 说明 |
|---|---|---|
| `COMFY_URL` | `http://127.0.0.1:8188` | ComfyUI 地址 |
| `COMFY_DIR` | `E:/ai/ComfyUI` | ComfyUI 根目录，用于推断 LoRA 目录、工作流与启动器 |
| `STUDIO_LORA_DIR` | `%COMFY_DIR%/models/loras` | LoRA 权重目录 |
| `STUDIO_OUT_DIR` | `<仓库上级>/output` | 作品输出根目录 |
| `STUDIO_DB` | `data/studio.db` | SQLite 路径 |
| `STUDIO_PYTHON` | `python` | `start_studio.bat` 使用的解释器 |
| `STUDIO_PORT` | `8788` | 启动脚本端口 |

其余参数（模型、采样、LoRA 策略、显存策略、Civitai Key 等）在「系统设置」里改，保存在数据库，不进 Git。

---

## 数据与隐私

- `data/`、`output/`、`uploads/`、`test-results/`、`*.db`、`*.log` 已被 `.gitignore` 排除，**请不要提交**。
- Civitai / AI 服务的 Key：装了 `keyring` 时存系统钥匙串；否则 Windows 用 DPAPI；再退化到本地 `0600` 文件。任何情况下都不回传明文。可选启用钥匙串：`pip install keyring`。
- 服务默认只监听 `127.0.0.1`，**没有账号体系与鉴权**；不要用 `--host 0.0.0.0` 把它暴露到局域网或公网。
- 作品原图在输出目录，数据库只存索引与快照；公开仓库前建议检查 `git status` 和 `git log --stat`，确认没有把个人作品或密钥带进去。

---

## 可选：导入 Danbooru 标签包

仓库不附带标签数据（第三方数据有各自的许可）。需要更丰富的标签库时：

1. 从 [BooruTagCart](https://github.com/xhoxye/BooruTagCart) 下载 `danbooru.csv`（含中文译名）。
2. 放到 `data/tagpack/danbooru.csv`。
3. 运行 `python tools/import_tagpack.py` 预览数量，确认后加 `--apply` 写入。
4. 脚本按英文片段去重，可重复执行；新分类默认不参与随机抽卡。

标签数据版权归 Danbooru 及其贡献者，使用时请遵守其条款并保留出处。

---

## 目录结构

```
app.py                 FastAPI 路由与校验
core.py                DB、提示词解析、参数冻结、提交与保存
scheduler.py           任务调度器（单 worker、状态机、重试对账）
lora_rules.py          LoRA 分类、兼容判定、候选池、分组/随机抽取
workflow_builder.py    ComfyUI 工作流构建与采样规划
paths.py               ComfyUI / 输出目录等路径解析
library.py             模型资产与下载
civitai.py             Civitai API 与图片缓存
inspiration.py         标签 / 配方 / 抽卡
creative_ai.py         AI 提示词服务（OpenAI 兼容）
meta_reader.py         PNG 元数据读写
tools/                 维护脚本（标签导入、LoRA 实测等）
tests/                 pytest 回归与浏览器测试
web/                   Vue 3 + TS 前端
dist/                  前端构建产物（发行 ZIP 包含）
```

---

## 测试

```bash
python -m pytest tests -q
```

`tests/e2e/` 下的脚本需要 Node、Playwright 与运行中的服务。
前端构建另需 `cd web && npm run build`（含 `vue-tsc` 类型检查）。

---

## 已知限制

- 单卡同一时间只跑一张（保存已与下一张提交重叠），不支持多卡并发；ComfyUI 的模型权重只在执行时加载，因此没有「下一张模型预热」。
- Civitai 的 `page` 参数已废弃，页码基于已加载数据切片。
- 8GB 显存下 4K + 多轮二采属于极限用法，未做自动降级。
- 未包含任何模型 / LoRA / 标签数据；Civitai 功能受其 API 与条款约束。

---

## 第三方与商标

- 与 Krea、ComfyUI、Civitai、Danbooru 均无隶属关系；相关名称与商标归各自所有者。
- ComfyUI 以独立进程运行，本仓库不包含其代码；模型权重、LoRA、标签数据请自行获取并遵守各自许可。
- 本项目代码以 MIT 许可发布，见 `LICENSE`。
