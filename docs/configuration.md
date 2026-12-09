# 配置说明（环境变量归属）

按默认平台、评分服务两个面分别说明；Compose 共享/覆盖关系如下：

## 平台 web（项目根 `.env`，由 `app.config.bootstrap_env()` 加载）

当前生效的平台设置：

| 变量 | 归属 |
|---|---|
| `SCORING_SERVICE_URL` | 评分服务地址，compose 内网默认 `http://scorer:8011` |
| `SCORING_SERVICE_TOKEN` | 平台→评分服务共享 Bearer；compose 把它映射给 scorer 的 `SCORER_API_TOKEN` |
| `SCORING_SERVICE_TIMEOUT` | 评分 HTTP 读超时（默认 900；服务侧评分照常继续） |
| `SCORING_BACKEND_FILE` | 活动端点固化文件，默认 `data/config/scoring_backend.json` |
| `SCORING_WORKERS` | 评分队列并发工人数 |
| `REVIEW_DAILY_QUOTA` | 专家每类每日推送配额 |
| `ADMIN_USERNAMES` / `ADMIN_PASSWORD` / `ADMIN_PASSWORD_RESET` | 后台管理员账号 |

## scorer 服务（容器环境变量，compose `environment:` 提供）

本地 `.pt` 原生推理：无 provider / OSS / runtime 依赖，不挂 `runtime/art_eval.env`。

| 变量 | 归属 |
|---|---|
| `SCORER_CHECKPOINT` / `SCORER_BACKBONE` | `/models/best.pt`、`/models/backbone`（`./data/scorer/model` ro 挂载） |
| `SCORER_DEVICE` | `cpu`（默认）/`cuda` |
| `SCORER_TTA` | 镜像翻转 TTA，默认 `1` |
| `SCORER_THREADS` / `SCORER_MAX_CONCURRENCY` | CPU 线程数 / 并发上限，默认 `2` |
| `SCORER_MODEL_ID` | 部署身份 id（默认 `art-score-clip`）；版本为权重+配置+TTA 自动指纹 |
| `SCORER_API_TOKEN` | 可选 Bearer；compose 默认继承 `SCORING_SERVICE_TOKEN` |

## 已移除：内置生图执行

内置生图执行已随顶层 `runtime/`、`scripts/` 一并移除：平台不再有
`GENERATION_ENABLED`/`ART_EVAL_ROOT/APP/ENV`/runtime 挂载逻辑，
`docker-compose.generation.yml` 与生图创建路由（`POST /api/upload`、
`POST /api/admin/library/generate`，现 404）已删除。历史生图条目/评价仍在
`items`/`evaluations`/`jobs` 表中可查看。旧 provider 域名 `extra_hosts`
与 provider/OSS SDK 依赖（原 `requirements/generation.txt`）也已随该
功能移除。

## 已移除的过时字段

- `.env`：`ART_EVAL_BASE_URL`/`ART_EVAL_API_KEY`/`ART_EVAL_POLL_INTERVAL`/
  `ART_EVAL_UPLOAD_TIMEOUT`/`ART_EVAL_NETWORK`（旧远程 HTTP 评分），`PORT`，
  `ART_EVAL_ROOT`/`ART_EVAL_APP`/`ART_EVAL_ENV`（容器内路径，归 overlay），
  `ART_EVAL_PROMPT`/`ART_EVAL_PROVINCE`（chat 流水线提示词/省份，本地模型
  不消费）；`ART_EVAL_CHAT_TIMEOUT` 改名为 `SCORING_SERVICE_TIMEOUT`。
- `runtime/art_eval.env`：未读的 FORMAT/SUMMARY/ANCHOR/PARALLEL 开关、
  `MAX_UPLOAD_IMAGE_DIM`、`SHORT_MEMORY_MAX_MESSAGES`、容器内存上限、
  构建期 `PYTHON_BASE_IMAGE`/`PIP_*`/`TORCH_*` 字段、`PORT`。

## 端口

`PORT` / `HOST` / `SCORER_PORT` **不是**支持的覆盖项。web 固定
`0.0.0.0:8766`、scorer 固定 `0.0.0.0:8011`（各自 Dockerfile uvicorn 旗标）。
改宿主端口请改 compose `ports:` 映射，不要加环境变量。
