# 独立评分服务（scorer）

平台（web）与评分模型分离成两个服务：web 只做 HTTP 客户端，scorer 常驻加载
本地 `.pt` 评分模型做原生推理。两边靠 `contracts/scoring.py` 的 **v1 版本化
契约**通信，替换后端实现不需要改平台代码或重启平台。

默认评分链路没有任何远程 API / OSS / provider / 旧 runtime 依赖：scorer 只挂
`./data/scorer/model`（checkpoint + backbone 配置），离线加载，CPU 推理。

## 拓扑

```
web (platform)                scorer (independent service)
  app/scoring/service.py  ──HTTP──▶  services/scorer (uvicorn, 1 worker)
  app/scoring/endpoints.py           engine: backend 单例 + 并发闸门
  app/scoring/queue.py               backends/torch_model.py
                                     /models/best.pt + /models/backbone (挂载, ro)
```

- scorer 只在 compose 内网暴露（无宿主端口），默认地址 `http://scorer:8011`。
- web 镜像不含评画 runtime/模型/凭据；内置生图执行、顶层 `runtime/`、
  `scripts/` 与 `docker-compose.generation.yml` 均已移除。

## 模型资产

- `./data/scorer/model/best.pt` — 评分 checkpoint（默认 seed-42 warm 版），
  compose 挂到 `/models/best.pt`。
- `./data/scorer/model/backbone/{config.json,preprocessor_config.json}` —
  CLIP backbone 配置/预处理器，挂到 `/models/backbone`；完整视觉权重随
  checkpoint 内提供，无需另挂 backbone 权重。
- `SCORER_DEVICE=cpu|cuda`、`SCORER_TTA=1`、`SCORER_THREADS=2`、
  `SCORER_MAX_CONCURRENCY=2`、`SCORER_MODEL_ID=art-score-clip`。
- 启动严格校验：缺权重/配置、checkpoint 头不匹配（`use_high_head`、
  `coarse5` 标签）、CUDA 不可用即不就绪，不下载、不静默降级。
- 模型身份版本是权重 + backbone 配置/预处理器 + TTA 的自动 sha256 指纹，
  模型换了指纹就变，无需手填版本号。

模型输出**只是分数**：`score.total` 为未夹取原始总分，
`prediction.pred_coarse5/pred_fine_score_band` 是训练档位表原值。模型不识别
画种、不生成评语、不门控照片——画种由上传/管理端人工选定（七个评审类别），
未分类条目在调用模型前就失败提示「请选择画种后重新评分」。平台展示侧把原生
`30-50`/`other`（<50）折到 `50以下` 桶，不改原始分/档位。

## v1 契约（contracts/scoring.py）

| 端点 | 说明 |
|---|---|
| `GET /v1/health` | 存活探针（公开），返回 api_version + 模型身份 + in_flight |
| `GET /v1/ready` | 就绪探针；未就绪回 503 + `detail`（有界脱敏）。令牌开启时要求 Bearer |
| `POST /v1/score` | multipart：`file` 字节 + `user_id` 表单字段 |

成功信封 `{api_version, model:{id,version}, image_url, result}`；
`image_url` 为空串（本地原图由平台 `/media/score/{id}` 直接提供）。
`result` 仍是既有评分卡结构，scorer 会在 `data.metadata` 加
`scoring_backend_id` / `scoring_backend_version` 溯源（不改 model_version/
score 字段）。错误：413 过大、4xx 空文件/不可解码、429 并发占满、503 未
就绪或推理失败（detail 有界脱敏，保留 timeout/状态码供重试分类）。

启动就绪 = 模型网络、权重与预处理器初始化完成（不做推理探针）；初始化失败服务保持存活但
`/v1/ready` 恒 503，不静默降级。

## 蓝绿切换（热插拔）

管理端 `PUT /api/admin/scoring-service {service_url}`：

1. 平台探测候选 `{url}/v1/ready`：HTTP 200 + api v1 + ready + 身份字段；
2. 通过则把 `{schema_version:1, service_url, model_id, model_version}` 原子
   写进 `data/config/scoring_backend.json`（同目录临时文件 + os.replace）；
3. 之后的评分请求读新端点；已在途的调用沿用请求起点的旧端点快照；
4. 探测失败（不可达/协议不符/未就绪/鉴权失败）→ 活动配置不变，报有界错误。

旧 scorer 由人下线：确认 `in_flight` 归零后再停容器，没有自动销毁。
客户端会校验响应 `model` 与固化身份一致，不一致按失败处理（不会悄悄用错
后端）。可选共享 Bearer：compose 里 web 的 `SCORING_SERVICE_TOKEN` 与 scorer
的 `SCORER_API_TOKEN` 都从同一个 `SCORING_SERVICE_TOKEN` 变量取值（scorer
侧可单独覆盖）；
令牌只进请求头，不落选择文件、不进管理端响应。

## 平台侧文件

- `app/scoring/service.py` — HTTP 客户端：multipart 上传字节、`timeout=(5s,
  SCORING_SERVICE_TIMEOUT)`、契约/身份校验、`build_result` ready/gated 不变。
- `app/scoring/endpoints.py` — 端点选择文件读写、URL 校验（http/https、无
  凭证/query/fragment）、`/v1/ready` 探测、原子切换。
- `app/scoring/routes.py` — `GET/PUT /api/admin/scoring-service`，管理员专属。
- `app/scoring/categories.py` — 画种校验 + `PUT /api/admin/score-items/{id}/category`，
  给未分类/失败条目人工指派类别（scoring 中条目拒改）。
- `python -m app.scoring`（及旧 `python -m app.local_scoring` 门面）保留
  `--image/--user-id/--output/--preflight` 信封协议，内部走 HTTP。
- 活动端点文件在 `.gitignore`（运行态）；无文件时用 `SCORING_SERVICE_URL`
  默认值，身份等探测到才生效。

## 部署

- `docker-compose.yml`：web + scorer 两服务，scorer 无宿主端口、
  `stop_grace_period: 15m`（在途评分排水）。`.devin/deploy/compose.remote.yml`
  同样加 scorer（`SCORER_IMAGE` 可指定预构建镜像）。
- `services/scorer/Dockerfile`：根上下文，COPY `contracts/`、`services/`、
  `app/__init__.py`+`app/common/`；`runtime/`、`data/` 整体不进构建上下文，
  torch 经 `TORCH_INDEX_URL`（官方 CPU wheel 源）安装，镜像内
  `HF_HUB_OFFLINE=1` / `TRANSFORMERS_OFFLINE=1`，不烘焙模型资产。
- `docker-compose.generation.yml`：已删除；生图执行已移除，与评分链路无关。
