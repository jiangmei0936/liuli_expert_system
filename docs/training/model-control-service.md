# Model Control 服务（受管评分候选执行器）

> `services/model_control/` 是唯一接触 Docker socket 的进程。Web 永不挂 socket；所有候选容器的创建/停止/权重删除都经此服务。本文只写真实接口与变量，不含模型/数据参数。

## 职责边界

- 只管理**自己标签**（`liuli.managed=true` + `liuli.owner=<sha256(HOST_DATA_DIR)[:16]>` + `liuli.candidate` + `liuli.model` + 固定容器名）的容器；外国主、异名、持久 ID 不符的容器一律不碰。
- 不写线上选择指针（`scoring_backend.json` 由 Web 侧 `publication.activate` 原子替换）；controller 只读指针做 stop/delete 守卫，并在 `/v1/ready` 暴露 `active_backend_relpath`/`active_backend_ok` 供 Web 比对一致性，不一致时 Web 侧发布/停止/删除禁用。
- 绝不自动训练、绝不自动部署、绝不自动启动已停容器；重启只做恢复核对。

## 启动变量

| 变量 | 含义 |
| --- | --- |
| `MODEL_CONTROL_BIND` / `MODEL_CONTROL_PORT` | 监听地址/端口（默认 `127.0.0.1:8078`；容器内 `0.0.0.0:8078`） |
| `MODEL_CONTROL_DATA_DIR` | **容器内**数据根（挂到 `/data`），控制面文件写在 `training/control/` |
| `MODEL_CONTROL_HOST_DATA_DIR` | **宿主侧**同一数据根的绝对路径，用于构造候选容器 bind 源；必须与容器挂载同源，不能错挂 overlay/容器内路径 |
| `MODEL_CONTROL_TOKEN_FILE` | controller 自身 Bearer 令牌文件；缺失/空白启动即失败（fail-closed） |
| `MODEL_CONTROL_DOCKER_NETWORK` | 候选容器加入的网络（如 `liuli-qa-net`），候选名即 DNS 名 `liuli-cand-<id 末 32 位>` |
| `MODEL_CONTROL_SCORER_IMAGE` | 固定 scorer 镜像标签，启动时解析并钉住本地 image ID |
| `MODEL_CONTROL_SCORER_TOKEN_FILE` | controller 可读路径，用于 readiness/活动量 Bearer 探测 |
| `MODEL_CONTROL_HOST_SCORER_TOKEN_FILE` | 该 token 的**宿主**绝对路径，作为候选容器 RO bind 源；`DATA_DIR==HOST_DATA_DIR` 时可省略由默认推导 |
| `MODEL_CONTROL_ALLOW_SYNTHETIC` | `=1` 且数据根存在 `.liuli-synthetic-only` marker 才允许合成模型 prepare/试评；合成模型永远不能发布 |

Web 侧用 `MODEL_CONTROL_URL` + `MODEL_CONTROL_TOKEN`/`MODEL_CONTROL_TOKEN_FILE` 调它（私有调用，禁 redirect，错误脱敏）。

## HTTP 接口（全部 `/v1` 含 ready 都要 Bearer，hmac 比较）

- `GET /v1/ready` → `ready`、`synthetic_prepare_allowed`、`active_backend_relpath`、`active_backend_ok`、docker/镜像解析状态
- `POST /v1/candidates`（body=`CandidateSpec`）→ 先 `validate_completed` 校验 run 产物（model_id/checkpoint SHA/inference_version 全等）→ 异步启动容器。同 ID 同 spec 幂等复用、异 spec 409。
- `GET /v1/candidates/{id}` → 记录；`starting` 只在探测到 `ready:true`+身份吻合时转 `ready`，消失/鉴权拒绝转 `failed`。
- `POST /v1/candidates/{id}/stop`（可选 spec body 做预受理墓碑）→ 串行化清理；消失确认只认 docker 404，失败保持 `stopping` 可重试；controller 只核当前线上指针与候选服务 in_flight（就绪必须严格 `in_flight==0`）；立即回滚目标/未结束任务等保护是 Web 侧 DB 守卫，不是 controller 职责。
- `GET /v1/models/{model_id}/delete-plan` → `model_files_plan` 精确两文件（`best.pt`/`last_state.pt`，含 bytes+sha256）+ `plan_sha256`；有未完成删除时返回原始冻结计划+进度。`eligible`/`blockers`/`warnings` 是 Web lifecycle 在计划之外附加的判定，不是 controller 字段。
- `POST /v1/models/{model_id}/delete`（body=`{confirm_model_id, plan_sha256}`）→ CAS 复核→逐文件再核 sha 后 `unlink`；持久回执按 model_id+planSHA 幂等（同计划重试 200、异计划 404/409）；绝不 `rmtree`、不动 report/bundle/request/manifest/反馈。

## 候选容器形态

镜像 `SCORER_IMAGE`、名 `liuli-cand-<candidate_id 最后 32 位>`、网络 `DOCKER_NETWORK`；挂载仅两项：spec 派生的 run 模型目录→`/model`（RO）与宿主 scorer token→`/secrets/scorer.token`（RO）；`--read-only` 根 + tmpfs `/tmp`（256m/noexec）、CPU 2、内存 12G、`SCORER_MAX_CONCURRENCY=1`、无 GPU/宿主端口、无生产 env/DB。默认最多 3 个自管 running/starting 实例。

## 目录级指针挂载

`SCORING_BACKEND_FILE` 必须指向控制目录**内**的文件（`data/training/control/scoring_backend.json`），且 Web 与 controller 双方挂载的都是该**目录**——单文件 bind 看不到 `os.replace` 之后的新 inode。正式切换前手工把旧选择原字节复制到新路径并校验，再确认双方 `active_backend_relpath` 一致。

## 并发与持久化

- 控制面文件均在 `training/control/`：`controller.lock`（自身单实例 flock）、`lifecycle.lock`（与 Web 两阶段 mutation 共享）、`candidates/*.json`、`deletions/*.json`；所有写入 flush+fsync+`os.replace`+父目录 fsync。
- prepare/start/stop/delete 都在共享锁内串行；shutdown flag 阻止迟到启动；SDK/网络失败一律保持 `stopping`/`deletion_failed` 可重试，绝不假称成功。

## 正式部署（当前生效）

正式 compose 服务 `model-control`（`.devin/deploy/compose.remote.yml`）：
镜像 `liuli-model-control:production-20261117T020231Z`，容器
`liuli_expert_model_control`，默认网络 alias `model-control`（Web 以
`http://model-control:8078` 访问），无宿主端口。

- `cap_drop ALL` + 唯一 `cap_add DAC_OVERRIDE`（只为读/删 `liuli-trainer`
  UMask077 产出的 run 权重/回执，不扩大挂载）+ `no-new-privileges` +
  只读根 + `/tmp` tmpfs（rw,noexec,nosuid,nodev,128m）
- 挂载仅：docker.sock、宿主 `data/training/{control,runs}` RW、
  `data/training/{models,versions}` RO、`config/{model-control,scorer}.token` RO；
  不挂整 `data/`、DB、`.env`
- env 见「启动变量」：`DATA_DIR=/data`、`HOST_DATA_DIR=/data/liuli_expert_system/data`、
  `TOKEN_FILE=/run/secrets/model-control.token`、`DOCKER_NETWORK=liuli_expert_system_default`、
  `SCORER_IMAGE=liuli-expert-scorer:siglip2-8band-production`、
  `SCORER_TOKEN_FILE=/run/secrets/scorer.token`、
  `HOST_SCORER_TOKEN_FILE=/data/liuli_expert_system/config/scorer.token`；无 `MODEL_CONTROL_ALLOW_SYNTHETIC`
