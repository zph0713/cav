# Cav 项目总计划

> 基线：`Forget-C/Jellyfish`（Apache-2.0），本地化分叉为 **Cav**。
> 目标：本地 GPU（ComfyUI）+ 本地存储 + 本地部署的 AI 短剧/漫剧生产工作台，剧本进 → 分镜 → 出图 → 出片。

---

## 0. 当前部署形态（已跑通）

| 组件 | 位置 | 说明 |
|---|---|---|
| `jellyfish` 容器 | NAS `172.17.0.1:13200` | FastAPI + 前端静态 + 本地文件存储（单容器） |
| `jellyfish-worker` 容器 | 同镜像 | 任务执行进程（`app.task_worker`），SQLite WAL |
| `comfy-gateway` 容器 | NAS `172.17.0.1:7862` | 协议转换 + 配方注册表 → ComfyUI |
| ComfyUI | Windows `192.168.0.3:8000`（RTX 4080 SUPER） | 底模 / LoRA / 工作流 |
| SSO 入口 | `https://hopezlab.familyds.net:28450/` | `jf-sso-gateway`(18506) + DSM 反代 28450 |
| 数据 | `/volume1/homes/zhoupeihao/jellyfish/{data,files}` | SQLite + 素材 |
| 源码 | `/opt/data/hermes_projects/jellyfish` | GitHub `zph0713/cav` |

---

## 1. 已经改完的（相对上游）

| # | 改动 | 位置 | 为什么要改 |
|---|---|---|---|
| 1 | 存储后端支持本地目录（`storage_backend=local`） | `backend/app/core/storage.py` | 摆脱 RustFS/S3，素材直接落 NAS 目录 |
| 2 | 本地后端抛 S3 语义的 `ClientError(404)` | 同上 | 上游用 `except ClientError` 判断"对象不存在"，异常类型不匹配会导致任务失败 |
| 3 | SQLite 默认值 `now()` → `CURRENT_TIMESTAMP` | `alembic/versions/*.py`、`models/base.py` | SQLite 没有 `now()`，建项目直接 500 |
| 4 | 运行前端静态 + SPA 回退 | `backend/app/main.py` | 单容器部署，省掉 nginx |
| 5 | `/files` 静态挂载 | 同上 | 本地存储的公开 URL |
| 6 | 独立 `task-worker` 部署 | `deploy_worker.sh` | 上游是 API/Worker 两进程，缺 Worker 时任务永远"排队中" |
| 7 | Worker 失败打印完整堆栈 | `app/task_worker.py` | 上游只存异常类名，无法定位 |
| 8 | 内置 `deepseek` 供应商 | `provider_bootstrap.py`、`model_provider_registry.py`、`text_capabilities.py` | 需要 DeepSeek 作为文本模型 |
| 9 | 前端 `env.js` 用运行时 `location.origin` | `Dockerfile.jf` | 空串会回退到 `http://localhost:8000`，图片全部加载失败 |
| 10 | comfy-gateway：OpenAI 兼容 + 配方注册表 + `/v1/inventory` | `shim/comfy_gateway.py`、`shim/recipes.json` | 让 Jellyfish 无需改代码即可用本地 ComfyUI |
| 11 | v-pred 采样修正 + 配方级负面词 | 同上 | NoobAI 等 v-pred 模型不加 `ModelSamplingDiscrete` 会发灰发平 |

---

## 2. 待改：按优先级

### P0｜品牌与工程基线（半天）

| 项 | 内容 |
|---|---|
| 改名 Cav | 前端标题/logo、`package.json` name、后端 `app_name`、镜像名 `cav:local`、容器名 |
| 去掉上游外链 | 站点链接、issue/文档跳转改为本地文档 |
| README | Cav 说明 + 上游署名（Apache-2.0 义务） |
| 版本与回滚 | `git tag v0.1.0`，部署脚本纳入仓库 |

### P1｜模型管理（1 天）

| 项 | 内容 | 验收 |
|---|---|---|
| 模型页分栏 | 「大语言模型」/「图像 · 视频模型」两个 tab，按 `category` 过滤 | 两个 tab 各自只出现对应类别 |
| 业务下拉硬绑类别 | 章节/文案类只传 `text`；画布抽卡只传 `image`/`video` | 章节里选不到生图模型 |
| 配方可视化 | 模型卡片展示"底模 + LoRA + 步数"（来自 `/v1/models` 的 `base`/`loras`） | 能看出每个模型由什么组成 |
| 模型清单页 | 展示 `/v1/inventory`：全部底模/LoRA、族归属、兼容底模、未使用项 | 能看到 15 底模 / 15 LoRA 全量 |

### P2｜章节模块重写（1–2 天，痛点最集中）

现状问题与目标：

| # | 现状 | 目标 |
|---|---|---|
| 1 | 章节不能删除 | `DELETE /chapters/{id}`，级联场次/分镜，二次确认 |
| 2 | 原文要手动填 | 「AI 生成原文」：主题/梗概 + 字数 + 风格 → LLM 出稿，可重生成/局部改写 |
| 3 | 新建场次不知怎么用 | 「AI 划分场次」：按时间/地点/人物切场，输出摘要 + 出场角色 + 预估时长，人工可改 |
| 4 | 逻辑不清晰 | 三段式：① 原文 → ② 场次 → ③ 分镜，每段显式"下一步" |
| 5 | 找不到确认/保存 | 显式三键：保存草稿 / 生成 / 确认进入下一步 + 保存状态提示 |

数据表结构保留（避免影响分镜/画布模块），只重写接口与页面。

### P3｜成片链路（2 天，当前完全缺失）

Jellyfish 到"镜头视频"为止，**没有配音、字幕、拼接**。需要补：

| 能力 | 做法 | 复用 |
|---|---|---|
| 配音 | CosyVoice 容器（已有，`18700`）→ 网关加 `/v1/audio/speech` | `platform/app/tts.py` |
| 字幕 | ffmpeg + 思源黑体（已装） | `platform/app/stages.py` |
| 拼接 | ffmpeg concat（含静音轨补 `anullsrc` 的坑） | 同上 |
| 一键成片 | 新服务/接口：按集把 shots 拉齐 → 配音 → 字幕 → 拼接 → 输出 mp4 | 同上 |

### P4｜模型族扩容（2–3 天）

当前只接了 SDXL 系 checkpoint。待接（每个都要独立的图结构）：

| 族 | 模型 | 用途 |
|---|---|---|
| Qwen-Image | `qwen_image_fp8` / `qwen_image_2.1_int8` | 中文提示词更强的出图 |
| Qwen-Image-Edit | `qwen_image_edit_2511` + Lightning LoRA | **参考图改图**（角色一致性关键） |
| Krea2 | `krea2_turbo_fp8` + 写实 LoRA | 真人短剧写实底图 |
| MiniMax H3 | `minimax_h3_ref2va` + turbo LoRA | 参考图生视频（角色一致性强） |
| LTX-2.3 | `ltx-2.3-22b-dev` + distilled LoRA | 快出稿视频 |

### P5｜运行可靠性（1 天）

| 项 | 内容 |
|---|---|
| 队列可视化 | 前端显示排队/运行/已完成任务，支持取消 |
| 并发控制 | 单卡串行（网关已有信号量），前端提示"前面还有 N 个任务" |
| 失败重试 | 任务级重试按钮（上游无） |
| 备份 | SQLite + files 目录定时备份到 `/volume1/home_backup_nas` |
| 监控 | 容器健康 + 磁盘水位告警（可挂现有 cron） |
| MCP | 目前 `MCP_ENABLED=false`；若要用脚本驱动画布，需配 `MCP_SECRET_KEY` |

---

## 3. 测试路线（每步都要过验收）

| 阶段 | 测什么 | 通过标准 |
|---|---|---|
| **T0 基线** | 登录、建项目、建角色、生成 4 视图、刷新后图片可见 | 全流程无 500，图片正常显示 |
| **T1 模型** | 分栏、类别隔离、配方卡片、inventory 页 | 章节里选不到生图模型；清单与 ComfyUI 一致 |
| **T2 章节** | 删章节、AI 生成原文、AI 划分场次、保存/确认 | 每步都有可见结果且可回退 |
| **T3 分镜** | 章节 → 场次 → 分镜切分、抽卡选模型 | 分镜条目与场次对上，抽卡可选图/视频模型 |
| **T4 视频** | 关键帧 → i2v → 播放 | 720×1280 / 5s 成片可播 |
| **T5 成片** | 配音、字幕、拼接、导出 | 一集 60s 竖屏，有人声有字幕 |
| **T6 连载** | 连续 2–3 集，角色一致性 | 同一角色跨镜不跑形 |

---

## 4. 关键决策记录

| 决策 | 结论 | 理由 |
|---|---|---|
| 底座 | 用 Jellyfish 框架，不重写 | 3307 文件里我们需要的（资产库/画布/任务）已成熟，重写成本高 |
| 存储 | 本地目录，不用 S3 | NAS 本地无必要引入对象存储 |
| 数据库 | SQLite（WAL） | 单用户够用；多用户再切 MySQL |
| 模型接入 | 网关配方化 | LoRA×底模组合不能靠人工记，必须写死成配方 |
| 模型类别 | 文本 / 图像视频 严格隔离 | 避免"用生图模型写剧本"这类误操作 |
| 多模态聊天 | 保留 | 用户明确要求 |
| 品牌 | Cav | 自用项目，不承接上游品牌 |
