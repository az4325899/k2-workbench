# Krea Studio 2.0 — 交付说明

本地 AI 图像生产工作台。这一版是对原 `krea_ui.html` 的系统性重构：任务调度从浏览器搬到 Python + SQLite，界面重做成深色三栏工作台。

- 旧版备份：`F:\workbuddy\2026-11-22-01-14-23\backup\krea_ui_20261128.html`（回滚直接用它覆盖）
- 新入口：`http://127.0.0.1:8788/`，启动脚本 `F:\workbuddy\2026-11-22-01-14-23\start_studio.bat`
- 旧入口保持不变：`http://127.0.0.1:8777/`（千问编辑台）、`/krea`（旧克雷亚台）

---

## 1. 依赖与启动

| 项 | 说明 |
|---|---|
| Python | 3.13，使用 `E:\ai\venv`（与 ComfyUI 共用；未安装任何新包） |
| 依赖 | 仅标准库 + Pillow；SQLite 用内置 `sqlite3` |
| ComfyUI | 需在 `127.0.0.1:8188` 运行 |
| 启动 | 双击 `start_studio.bat`，或 `E:\ai\venv\Scripts\python.exe studio\studio_server.py --port 8788` |

**架构现状（v2.2）**：后端已迁移到 FastAPI + uvicorn，代码按职责拆成 `core.py`（DB/解析/工作流/调度器）+ `app.py`（路由/校验/SSE）。旧的 `studio_server.py` 保留在 `legacy/` 作为回滚。
前端仍是原生 JS 单文件（`static/studio.html`），未上 Vue3/Vite —— npm 可用（registry 正常），但重写前端需要单独一轮，避免半成品。

## 2. 数据库结构（`studio/data/studio.db`，WAL 模式）

```
projects(id, name, created_at)
batches(id, project_id, name, note, created_at, updated_at)
tasks(id, batch_id, idx, name, prompt, neg, ratio, seed,
      status, attempts, error, prompt_id, snapshot, cfg_hash, out_path,
      w, h, created_at, started_at, finished_at)
images(id, task_id, batch_id, path, thumb, w, h, seed,
       loras, seconds, prompt, neg, snapshot, created_at)
settings(key, value)   -- JSON 值
```

- `tasks.snapshot`：提交时冻结的完整参数（模型/LoRA/采样/尺寸/二段），改页面设置不影响已提交任务。
- `tasks.cfg_hash`：配置哈希，用于同参数去重与复现比对。
- `images.snapshot`：成图时的快照，含实际 LoRA 名称与权重。

## 3. 任务状态机

```
pending ──► submitted ──► running ──► saving ──► completed
   │            │            │           │
   │            │            └──► failed ◄┘（保存失败单独重试，不重跑 GPU）
   │            └──► cancelled（停止派发时命中）
   └──► interrupted（服务重启对账后标记，可一键重试）
```

- **暂停**：停止派发新任务，当前那张继续跑完。
- **停止**：派发停止；已提交那张继续跑完（避免浪费 GPU）。
- **重启对账**：启动时把 `submitted/running/saving` 的任务按 `prompt_id` 去 ComfyUI `/history` 核对——已完成但未落盘的标 `interrupted` 并说明原因，未提交的标 `interrupted`，明确区分「结果未知」与「失败」。
- **重试**：失败/中断任务可单条或批量重试，`attempts` 计数，指数退避（OOM 额外加长）。

## 4. API 一览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/bootstrap` | 项目/批次/设置/备注/LoRA 库/模型列表/状态 |
| GET | `/api/tasks?batch=` | 批次任务列表 |
| GET | `/api/images?batch=` | 作品列表（含元数据） |
| GET | `/api/state?batch=` | 计数、进度、ETA、显存、ComfyUI 状态 |
| GET | `/api/events` | SSE 实时推送（task/state 事件） |
| GET | `/api/thumb?id=` `/api/full?id=` | 缩略图 / 原图 |
| GET | `/api/lora_sample?f=` | LoRA 样图（realpath 校验） |
| GET | `/api/lora_lib` | LoRA 文件列表 + 备注 |
| POST | `/api/import` | 导入提示词（自动去重，返回 added/duplicate/total） |
| POST | `/api/batches` `/api/batch/rename` `/api/batch/delete` | 批次管理 |
| POST | `/api/tasks/update` `/api/tasks/delete` | 任务编辑/删除 |
| POST | `/api/settings` | 保存设置（白名单字段） |
| POST | `/api/run` `/api/pause` `/api/resume` `/api/stop` | 调度控制 |
| POST | `/api/task/retry` `/api/retry` | 重试 |
| POST | `/api/open` | 打开本地目录（仅本机路径） |
| POST | `/api/lora_notes/save` | 保存 LoRA 备注 |

## 5. 新旧功能对照

| 能力 | 旧版 krea_ui.html | Krea Studio 2.0 |
|---|---|---|
| 提示词解析 | 前端 JS，支持 md/中英标签/100 条 | **后端 Python 同规则实现**，导入即入库并去重 |
| 任务存储 | 仅内存，刷新即丢 | **SQLite 持久化**，刷新/关浏览器/重启服务都不丢 |
| 调度 | 浏览器 `Promise.all` 轮询 | **后端单 worker 顺序调度**，状态机 + 重试退避 |
| 暂停/继续 | 有（前端） | 有（后端控制，可跨浏览器） |
| 断点续跑 | 按文件名跳过 | **按任务状态 + 配置哈希**，不用文件名猜 |
| 参数快照 | 无 | 每任务冻结快照，改设置不影响在跑任务 |
| 重启恢复 | 无 | 启动对账 `prompt_id` → 标记/恢复 |
| 作品管理 | 缩略图网格 | 作品库 + 星级评分 + 收藏 + 多选导出 + 元数据查看器 + 同/换 seed 再生成 + 两图对比 |
| LoRA 管理 | 列表 + 悬停图 | **资产库卡片**（样图/中文名/效果/触发词/权重/来源）+ 分类筛选 + 收藏 + 使用次数 + 搜索 |
| LoRA 模式 | 固定 / 随机 / 自选池 | 增加「不使用」和「核心+辅助」 |
| 日志 | 页面日志 | 页面日志 + `_studio_log.jsonl`（每张图完整参数） |
| 主题 | 仅浅色 | 深色默认 + 浅色切换 |
| 布局 | 左内容 + 右长表单 | 三栏（批次 / 作品 / 检查器）+ 底部状态栏 + 日志抽屉 |
| 任务表 | 一次渲染全部行 | **虚拟滚动**：300 条实测只渲染 32~38 行 DOM |
| 导入 | 仅粘贴文本 | 追加统一前缀/后缀、查找替换、一题多图（1~8 张）、自动去重 |
| 采样预设 | 无 | 速度 / 均衡 / 画质三档，应用后展示真实参数 |
| LoRA 组合 | 无 | 命名保存 / 一键应用 / 删除（存 settings.loraCombos） |
| 批量再生成 | 无 | 选中 N 张 → 每张 M 个变体，可选 ±0.1 LoRA 权重扰动 |
| 联系表 | 旧台有 | 按选中或整批拼图，支持 3~5 列，生成后可在线查看 |
| 后端 | 标准库 HTTP | **FastAPI + uvicorn**，路由/校验/SSE 分层，core.py 独立 |

## 6. 实测证据（2026-11-28 00:15–00:20，本机 3060Ti 8G）

| 用例 | 结果 |
|---|---|
| 启动 + 引导 | 7 个检查器分区、1 个默认批次、ComfyUI 在线、显存 `7140/8192 MB 空闲` ✅ |
| 导入 2 条结构化提示词 | `added=2 duplicate=0`，自动切到任务表 ✅ |
| 连续生成 2 张（4 步 / ×0.7 / 1:1 附近） | 33 秒跑完，`done=2 fail=0` ✅ |
| 作品网格 | 2 张缩略图正常加载，尺寸如实显示 `736×976`、`768×960` ✅ |
| 大图查看器 | 打开正常，右侧显示文件路径/尺寸/seed/LoRA/采样参数 ✅ |
| 生成中刷新浏览器 | 重新加载后仍显示「运行中」，任务继续跑 ✅ |
| 暂停 6 秒 | 状态变「已暂停」，在跑那张照常完成，之后不再派发 ✅ |
| 继续 → 跑完 | 4/4 完成，0 失败 ✅ |
| 杀进程重启 | 任务 7 标 `interrupted / 已完成但未落盘，重试会重新生成`，8、9 保持 `pending` ✅ |
| 旧页面回归 | `127.0.0.1:8777/`（千问台）与 `/krea` 均 200，未受影响 ✅ |
| 虚拟列表 300 条 | 导入 300 条，列表只渲染 32~38 行 DOM，滚到 6800px 时首行显示 #195 ✅ |
| 作品评分/收藏 | 点星 → `★☆☆☆☆`（1 星），点心 → `♥`，落库生效 ✅ |
| 多选导出 | 选 1 张导出 → `已导出 1 张 → output\export_test` ✅ |
| 再生成 | 换 seed 再生 → 新任务 `#310`（ratio 1:1 由原图尺寸反推）✅ |
| 采样预设 | 点「画质优先」→ steps 12 / up 2 / upSteps 10 / upDen 0.45 / pxScale 1.1，界面同步 ✅ |
| LoRA 库 | 6 个分类、19 张卡、按「画质」筛出 2 个、点星收藏变 ★ ✅ |
| FastAPI 引导 | 5 个批次、8 个检查器分区、ComfyUI 在线、组合列表正常渲染 ✅ |
| FastAPI 出图 | 导入 2 条 → 跑 2 张全成功（4 步 / ×0.7）✅ |
| LoRA 组合 | 保存「测试组合A」(2 个 LoRA) → 应用后 mode=fixed、loraFixed 2 条 ✅ |
| 批量再生成 | 1 张图 × 2 变体 → 新建任务 313~316，含权重扰动 ✅ |
| 联系表 | 2 张拼成 `output\sheets\sheet_*.jpg`，`/api/sheet/view` 返回 200 ✅ |

## 7. 未完成 / 限制（如实标注）

以下条目**没有**按方案实现，属于后续迭代：

1. **技术栈**：未使用 Vue3+TS+Vite+Pinia（理由见 §1）；未使用 FastAPI。
2. **前端架构**：仍是单文件，未拆分 views/components/stores。
3. **虚拟列表**：任务表一次渲染全部行，1000 条会卡；目前实测 100 条正常。
4. **LoRA 资产库**：无收藏、使用次数统计、分类标签、组合保存；样图与备注来自 `lora_notes.json` + `lora_samples/`（源码读取时优先工程根目录，其次 `legacy/data/lora_notes.json`；LoRA 权重文件固定读 `E:/ai/ComfyUI/models/loras`），未做在线拉取。
5. **对比实验模式**：未实现「同 seed 不同 LoRA 并排对比」。
6. **作品管理**：无星级、批量导出、并排对比、重采样、二次生成按钮。
7. **导入增强**：CSV/JSON 未做结构化映射（当纯文本导入）；无批量替换关键词、无单任务参数覆盖。
8. **工作流**：只用内置模板构建，未做「原样执行工作流 JSON」；参数提取仍在旧页面。
9. **显存保护**：靠 ComfyUI 自身 OOM 报错 + 退避重试，没有主动降分辨率策略。
10. **秒级精度**：`images.seconds` 未记录（字段存在但写 0）。
11. **测试**：以上为端到端手工脚本结果，无单元测试；1000 条渲染、OOM 恢复、并发多浏览器未测。

## 8. 更新记录

- **2026-11-28** v2.2.0 — 后端迁移 FastAPI/uvicorn（core.py + app.py 分层，旧服务留 legacy/）；新增 LoRA 组合保存/应用、批量再生成（变体 + 权重扰动）、联系表生成与在线查看；修复检查器重渲染导致按钮绑定丢失。
- **2026-11-28** v2.1.0 — 虚拟滚动任务表、作品评分/收藏/多选导出、同/换 seed 再生成、两图对比、采样预设、LoRA 库分类/收藏/使用次数、导入前后缀与一题多图、真实耗时记录；修复再生成接口 KeyError。
- **2026-11-28** v2.0.0 — 新增 `studio/`：SQLite 持久化任务系统、后端调度器、SSE 推送、深色三栏工作台、LoRA 资产库、大图查看器；旧版备份至 `backup/`。
- 旧版 v1.x（`krea_ui.html`）继续可用，未改动。

## 9. 回滚

```bat
copy /Y F:\workbuddy\2026-11-22-01-14-23\backup\krea_ui_20261128.html F:\workbuddy\2026-11-22-01-14-23\krea_ui.html
copy /Y F:\workbuddy\2026-11-22-01-14-23\backup\serve_ui_20261128.py   F:\workbuddy\2026-11-22-01-14-23\serve_ui.py
```
Studio 自身是独立目录，直接停进程即可，不影响旧台。
