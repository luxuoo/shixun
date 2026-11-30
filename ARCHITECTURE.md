# 项目架构文档 — AI 编程实训辅助教学系统

> 整理日期：2026-11-17 · 对应代码分支：`main`（含权限隔离、截止规则与评价快照体系）
> 本文档描述系统的整体架构、模块划分、数据模型、API 分组与部署体系。

---

## 1. 系统概览

本项目是一个面向编程实训教学的 **AI 辅助教学平台**，集成 MiMo / DeepSeek 大模型，提供智能提示、代码分析、自动评分与过程性评价。按用户角色分为三端：

| 端 | 核心功能 |
|---|---|
| 学生端 | 分步实训任务（Python / Web / YOLO）、三级渐进式 AI 提示、代码 AI 分析、自动评分、成绩雷达图/趋势、AI 对话历史、自评/互评 |
| 教师端 | 学生/班级/任务管理（AI 自动分解步骤）、提交审核（AI×0.6 + 教师×0.4 加权）、课堂点名、过程性评价看板、评价方案 AI 辅助生成 |
| 管理员端 | 用户管理与批量注册、系统设置（注册/AI/自动评分开关、提示上限）、数据面板、AI 日志、部署运维页 |

### 技术栈总览

| 层 | 技术 |
|---|---|
| 前端 | Vue 3.4 + TypeScript + Vite 5 + Naive UI + Pinia + Monaco Editor |
| 后端 | Python 3.10+ / FastAPI / Uvicorn / SQLAlchemy 2.0（异步）/ Pydantic v2 |
| 数据库 | SQLite（aiosqlite 异步驱动，WAL 模式） |
| 认证 | JWT（python-jose，HS256）+ bcrypt（passlib，锁定 4.0.1） |
| AI | OpenAI 兼容接口，双服务商（deepseek / mimo）可切换 |
| 部署 | Nginx + systemd 或 Docker Compose；自研"版本目录 + 软链切换"发布体系 |

### 目录结构

```
learning-system/
├── backend/          # FastAPI 后端
├── frontend/         # Vue 3 前端
├── database/         # 参考初始化 SQL（init.sql）
├── ops/              # 发布/回滚/运维脚本 + webhook
├── uploads/          # 本地文件存储（images/、videos/）
├── .deploy/          # 发布体系运行时目录（releases/、shared/、日志）
├── docker-compose.yml
├── nginx.conf        # 宝塔生产参考配置
├── deploy.sh         # 兼容入口（转发到 ops 脚本）
├── code.py           # 独立示例：YOLO 智慧交通演示代码（教学素材，与系统运行无关）
├── README.md / DEPLOY.md
└── .env.example      # 配置模板
```

---

## 2. 后端架构（backend/）

### 2.1 分层结构

```
app/
├── main.py           # 入口：FastAPI app、lifespan 初始化、路由注册、CORS/GZip、/uploads 静态挂载、/health
├── api/              # 路由层（7 个分组，见 2.3）
├── services/         # ai_service.py（AI 封装）、app_settings.py（数据库运行时配置层）
├── models/           # SQLAlchemy ORM（user/task/submission/ai_log/app_setting/evaluation）
├── schemas/          # Pydantic DTO（user/task/submission/evaluation）
├── prompts/          # 提示词独立管理（system / scoring / hint_levels / evaluation）
└── core/             # config.py（Settings）、database.py（异步引擎）、security.py（JWT+权限）
```

依赖链：`api → services → models + schemas → core`，提示词与业务逻辑解耦。

### 2.2 认证与权限（core/security.py）

- HTTP Bearer JWT：`jose.jwt.decode`（HS256，`SECRET_KEY`，`sub`=username，默认 24h 过期）。
- 密码 bcrypt（passlib CryptContext）。
- 三级 FastAPI 依赖：`get_current_user` → `get_current_teacher`（teacher/admin）→ `get_current_admin`（admin）。

### 2.3 API 路由分组（均挂在 `/api` 前缀下）

| 分组 | 文件 | 前缀 | 主要端点 |
|---|---|---|---|
| 认证/用户/班级 | `api/auth.py` | `/api/auth` | login、register、batch-register、change-password、settings、me、classes、users CRUD、toggle |
| 任务 | `api/tasks.py` | `/api/tasks` | 任务与步骤 CRUD、`POST /ai-decompose`（AI 分解步骤） |
| 提交 | `api/submissions.py` | `/api/submissions` | 提交（BackgroundTasks 异步 AI 评分）、列表/详情、`/scores/my`、`/{id}/rescore` |
| AI | `api/ai.py` | `/api/ai` | hint（三级提示）、analyze、score、history、provider |
| 管理后台 | `api/admin.py` | `/api/admin` | ai-config/provider 切换与测试、dashboard、students CRUD、submissions 人工/批量评分、ai-stats/ai-logs、classes 与分班、rollcall、system-stats、成绩 CSV 导出 |
| 过程性评价 | `api/evaluation.py` | `/api/evaluation` | 最大模块（33 路由）：templates/phases/indicators/scorers CRUD、records（batch/self-eval/peer-eval/auto-collect）、dashboard（radar/trend/ranking）、AI 端点（generate-template、suggest-indicators、diagnose、class-insight） |
| 部署运维 | `api/ops.py` | `/api/admin/ops` | status/check/log、deploy/rollback（调用 ops/*.sh，需 `OPS_ENABLED=true`） |

另：`GET /`、`GET /health`（暴露 commit/构建时间/PID 供运维页判活）、Swagger `/docs`。

### 2.4 数据库连接与迁移策略（core/database.py）

- `create_async_engine("sqlite+aiosqlite:///./data/teaching.db")`，连接超时 30s，启动设置 `PRAGMA journal_mode=WAL`。
- **无 Alembic**，采用自研轻量迁移：
  - `init_db()` 逐表 `create(checkfirst=True)`；
  - `_ensure_columns()` 用 `PRAGMA table_info` 对比模型自动 `ADD COLUMN`；
  - `_INDEXES` 显式 `CREATE INDEX IF NOT EXISTS` 补索引（约 23 条）。
- `database/init.sql` 为参考建表脚本；`backend/init_data.py` 初始化默认班级/账号/示例任务。

### 2.5 AI 服务层（services/ai_service.py）

- AsyncOpenAI 兼容客户端；双服务商能力表 `PROVIDER_CAPS`（deepseek 支持 json_mode、关闭思考模式）。
- 429/5xx/超时指数退避重试；缺密钥自动回退另一家；异常统一封装为 `AiServiceError`（前端可读 detail）。
- `services/app_settings.py`：数据库运行时配置层（`app_settings` 表）优先于 `.env`，多 worker 通过戳记文件同步。

### 2.6 启动方式

```bash
# 开发
cd backend && pip install -r requirements.txt
python init_data.py
uvicorn app.main:app --reload --port 8000

# Docker：backend/Dockerfile（python:3.11-slim）
# 生产：systemd（ops/install-service.sh，服务名 learning-system）
```

默认账号：admin / teacher1 / student1 / test。

---

## 3. 前端架构（frontend/）

### 3.1 技术栈与构建

- Vue 3.4 + TS + Vite 5 + Naive UI 2.37 + Pinia 2 + vue-router 4 + axios + Monaco Editor 0.45 + marked。
- 构建：`vue-tsc && vite build`；`vite.config.ts` dev 端口 3000，`/api`、`/uploads` 代理到 `localhost:8000`；rollup manualChunks 分包（monaco / naive-ui / vue-vendor / markdown / vendor）。

### 3.2 状态管理与 API 层

- `stores/user.ts`：token（localStorage）、用户信息、`isTeacher`/`isAdmin` 计算属性、`lastError` 容错（服务重启不误踢出）。
- `stores/theme.ts`：主题（浅色/深色）。
- `api/index.ts`：axios 实例（`baseURL: '/api'`，timeout 120s），请求拦截注入 Bearer；响应拦截 401 清 token 跳登录、502/503/504 视为"服务重启中"不踢出。导出 `authApi / taskApi / submissionApi / aiApi / opsApi / adminApi / evalApi`。

### 3.3 路由与页面（router/index.ts，history 模式 + 角色守卫）

| 端 | 布局 | 页面 |
|---|---|---|
| 公共 | — | `/login`、`/register` |
| 学生 | `StudentLayout.vue` | Home、TaskList、TaskDetail、Submissions、Scores、AI-History、ProcessEval、SelfEval |
| 教师/管理 | `AdminLayout.vue` | Dashboard、students、tasks、submissions、ai-stats、classes、roll-call、grade-manage、process-eval、process-eval-config、score-entry；admin 专属：users、system-stats、ops、ai-config |

关键组件：`CodeEditor.vue`（Monaco）、`AiChat.vue`、`FileUpload.vue`、`StepNav.vue`、`StarBackground.vue`、`AoraBot.ts`（Web Component 吉祥物）。

---

## 4. 数据模型（backend/app/models/ + database/init.sql）

### 4.1 表清单

| 模型 | 表名 | 说明 |
|---|---|---|
| User | users | username / role(student·teacher·admin) / class_id / is_active / last_login |
| Class | classes | name / teacher_id |
| Task | tasks | title / category / difficulty / total_steps / cover_image / created_by |
| TaskStep | task_steps | task_id + step_order 唯一；requirements / reference_code / hints_available |
| Submission | submissions | 用户×任务×步骤代码提交；ai_score / teacher_score / final_score / file_attachments(JSON) |
| AiLog | ai_logs | request_type(hint·analyze·score·score_error)、hint_level 1-3、tokens_used |
| Score | scores | (user_id, task_id) 唯一；ai_total / completion / attendance / bonus / final / rollcall_count |
| RollcallRecord | rollcall_records | 课堂点名出勤 |
| LoginRecord | login_records | 登录考勤（按日期去重） |
| AppSetting | app_settings | 运行时 KV，覆盖 .env（如 `ai.<provider>.api_key`） |
| EvalTemplate | eval_templates | 评价方案模板，version / is_active |
| EvalPhase | eval_phases | 课前/课中/课后 + 权重（级联删除） |
| EvalIndicator | eval_indicators | 指标：weight / max_score / capability_dim(knowledge·skill·quality·innovation) / data_source / auto_collect |
| EvalScorerConfig | eval_scorer_configs | 评分主体（self/teacher/peer/mentor）权重 |
| EvalRecord | eval_records | 得分明细，可溯源（evidence_type / evidence_id） |
| EvalSnapshot | eval_snapshots | 总分/阶段分/维度分 JSON 快照（趋势图数据源） |

> 注：`init.sql` 中还有 `grade_schemes / grade_items / grade_records`（旧成绩方案表），ORM 模型未定义，疑似遗留。

### 4.2 关系要点

- Class 1—N User；Task 1—N TaskStep；User×TaskStep 1—N Submission。
- EvalTemplate 1—N EvalPhase 1—N EvalIndicator 1—N EvalScorerConfig；EvalRecord N—1 Indicator/Template/Student。
- 级联删除：`delete-orphan` + `ondelete=CASCADE`。

### 4.3 评价体系设计

- 阶段：课前 / 课中 / 课后，各带权重。
- 四维能力标签：知识基础、工法职业素养、创新贡献（+ skill）。
- AI 评分四维：正确性 40% / 风格 20% / 完成度 30% / 创新性 10%。
- 综合得分：AI×0.6 + 教师×0.4（提交审核）。

---

## 5. 部署与运维

### 5.1 发布体系（ops/）— "版本目录 + 软链切换"

- `ops/_common.sh` 定义约定：`.deploy/releases/<版本>`（独立构建目录）、`.deploy/current`（软链）、`.deploy/shared`（跨版本共享 db/uploads/.env）、`state.json`、`ops.lock`。
- `ops/deploy.sh`：拉代码 → 构建（pip/npm 走国内镜像）→ 切软链 → systemd 重启 → 健康检查（`OPS_HEALTH_URL`），**失败自动回滚**；支持 `--ref/--force/--force-rebuild/--actor/--no-restart/--skip-health`。
- `ops/rollback.sh`（秒级切回历史版本）、`recover.sh`（应急切最近成功版）、`status.sh`、`rotate-secret.sh`（轮换 JWT 密钥，强制全员重登）。
- `ops/install-service.sh`：首次安装 systemd 单元；`migrate-from-legacy.sh`：老式 git pull 部署迁移。
- `ops/webhook.py`：零依赖 GitHub push webhook（默认 127.0.0.1:9100，HMAC-SHA256 校验 `OPS_WEBHOOK_SECRET`，自动触发 deploy.sh）。
- 根 `deploy.sh`：兼容入口，已初始化则提示使用 ops 脚本。

### 5.2 Docker（docker-compose.yml）

| 服务 | 构建 | 端口 | 持久化 |
|---|---|---|---|
| frontend | `./frontend`（node:18-alpine 构建 → nginx:alpine） | 3000→80 | — |
| backend | `./backend`（python:3.11-slim） | 8000 | 命名卷 `backend-data`、`backend-uploads`；`env_file: ./backend/.env` |

### 5.3 Nginx（nginx.conf，宝塔生产配置）

- 静态根指向 `frontend/dist`；gzip 开启；`/assets/` 强缓存 1 年、`index.html` no-cache。
- `/api/`、`/docs`、`/openapi.json` 反代 `127.0.0.1:8000`，`proxy_read_timeout 180s` 适配慢 AI 响应。
- `/uploads/` alias 直出后端上传目录（7 天缓存）。
- 详细步骤见 `DEPLOY.md`（宝塔面板部署教程）。

### 5.4 文件存储（uploads/）

- 后端本地磁盘：`UPLOAD_DIR`（默认 `./uploads`），启动自动创建 `images/`、`videos/`；FastAPI StaticFiles 挂载 `/uploads`。
- 提交附件元信息以 JSON 存于 `submissions.file_attachments`。
- 前端 `FileUpload.vue` 默认指向 `/api/upload`，后端暂无该路由（预留未接线，勿依赖）。

---

## 6. 配置管理（.env.example，8 类）

| 类别 | 键 |
|---|---|
| 应用 | `APP_NAME`、`DEBUG`、`SQL_ECHO` |
| 数据库 | `DATABASE_URL`（sqlite+aiosqlite） |
| AI 通用 | `AI_PROVIDER`（deepseek\|mimo）、`AI_TIMEOUT`、`AI_MAX_RETRIES` |
| AI 密钥 | `DEEPSEEK_API_KEY/API_URL/MODEL`、`MIMO_API_KEY/API_URL/MODEL`（可只填一家自动回退；`app_settings` 表可运行时覆盖） |
| 安全 | `SECRET_KEY`（使用默认值时启动告警）、`ACCESS_TOKEN_EXPIRE_MINUTES` |
| 上传 | `UPLOAD_DIR`、`MAX_FILE_SIZE`(10MB) |
| CORS | `CORS_ORIGINS`（JSON 数组） |
| 部署运维 | `OPS_ENABLED/SERVICE/HEALTH_URL/PROJECT_DIR/WEBHOOK_SECRET/WEBHOOK_PORT/BRANCH`、`PIP_INDEX_URL`、`NPM_REGISTRY`、`INSTALL_TIMEOUT` |

> 安全提示：`.env` 含真实密钥，禁止提交与外传；密钥轮换用管理后台或 `ops/rotate-secret.sh`。

---

## 7. 已知注意点

1. **无正式迁移框架**：SQLite + 自研补列/补索引，改模型需同步维护 `database.py` 的 `_ensure_columns` 与 `_INDEXES`。
2. **遗留表**：`grade_schemes/grade_items/grade_records` 仅存在于 init.sql，无 ORM 对应。
3. **`/api/upload` 未实现**：前端上传组件目标路由后端缺失。
4. **bcrypt 版本锁定 4.0.1**：`requirements.txt` 有注释说明，勿随意升级（与 passlib 兼容性问题）。
5. **根目录 `code.py`** 为 YOLO 智慧交通教学示例，独立运行，不参与系统服务。
