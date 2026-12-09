# 训练 worker 服务（P3）运维说明

独立训练 worker 是平台唯一启动训练/评估的通道。它只做队列守护与子进程管理：
收到 `POST /v1/jobs` 后把 `TrainingJobSpec` 写入 `training/jobs/<job_id>/request.json`，
同一时刻**最多一个** `services/trainer/runner.py` 子进程执行，其余排队。
所有数值逻辑都在 runner CLI 内；worker 与 Web 均不 import torch/transformers/runner/data。

## 进程边界

- worker API：`services/trainer/api.py`（FastAPI，单实例；启动时对数据根加
  `training/jobs/worker.lock` 文件锁（与任务卷共享），第二个实例拒绝启动）。
- runner 入口：`services/trainer/process_entry.py`（stdlib 包装：
  校验 `--parent-pid` 与 `PR_SET_PDEATHSIG` 父亡即退，再 `runpy` 固定转发到
  `services.trainer.runner`；不接受任意模块/命令）。
- 产物目录：`training/runs/<job_id>/`（runner 写入 request/progress/events/report/result/bundle）。
- 任务状态目录：`training/jobs/<job_id>/`（worker 写入 job.json/request.json/runner.log）。
- Web 侧客户端只读 `os.environ` 的 `TRAINER_URL`/`TRAINER_TOKEN`/`TRAINER_TOKEN_FILE`，
  不走 `app.config` 注册表。

## 环境变量（worker 侧）

| 变量 | 是否必需 | 说明 |
| --- | --- | --- |
| `TRAINER_DATA_DIR` | **必需**（无默认） | 训练数据根；manifest/资产相对路径一律据此解析，请求不得自带文件路径 |
| `TRAINER_TOKEN_FILE` | **必需** | 单行 Bearer 令牌文件，建议 `chmod 600`；缺失或为空 → 启动即失败 |
| `TRAINER_BIND` | 默认 `127.0.0.1` | 绑定地址；容器内可用 `0.0.0.0`（仅私网网桥可达，**禁止发布宿主端口**） |
| `TRAINER_PORT` | 默认 `8077` | 端口 |
| `TRAINER_PYTHON` | 默认 `sys.executable` | runner 子进程解释器；主机薄环境自带 `.pth` 继承验证栈时无需另指 |
| `TRAINER_ALLOW_SYNTHETIC` | 未设 | 置 `1` 才允许 `source_root` 为合成/玩具 bundle |
| `TRAINER_CANCEL_GRACE` | 默认 `15` 秒 | 取消标记写入后等待 runner 自查的宽限，再升级到信号终止 |

## 鉴权

- **所有 `/v1` 端点（含 `/v1/ready`）**都强制 `Authorization: Bearer <token>`
  （大小写不敏感 scheme、`hmac.compare_digest` 恒定时间比较）。
- 令牌只存在两类受保护位置：worker 侧 `TRAINER_TOKEN_FILE`（文件，权限 600）与
  Web 侧 `TRAINER_TOKEN` 环境变量；**不会出现在任何响应体或日志里**
  （`app.common.redact.scrub` 统一遮蔽 Bearer/密钥形态），但令牌文件本身是落盘
  凭据，须按机密管理，不进版本库不进镜像。
- Web→worker 超时：submit POST 20s、cancel POST 30s、GET 10s、ready 5s。
  submit 超时/5xx 代表“可能已受理”：Web 端把任务标为 `submission_unknown`
  并按**同一 job_id** 轮询，绝不自动换 ID 重发（worker 端同 ID 同 body 幂等、
  同 ID 异 body 返回 409）。4xx 是确定性拒绝 → `submission_failed`。

## 令牌创建（非破坏性：永不覆盖已有令牌文件）

```bash
mkdir -p config
# noclobber：文件已存在则直接失败，不会清空现有令牌
( set -o noclobber; umask 077; openssl rand -hex 32 > config/trainer.token )
chmod 600 config/trainer.token
```

## 主机独立运行（当前推荐：Docker GPU 因宿主 NVML 异常不可用）

一次性准备薄环境（只建一次；API 依赖进新 venv，科学栈经 `.pth` 只读继承，
**研究 venv `/root/liuli_art_train_code/.venv` 与 conda base 均不被修改**）：

```bash
/root/liuli_art_train_code/.venv/bin/python -m venv .venvs/trainer
cat > .venvs/trainer/lib/python3.10/site-packages/research.pth <<'EOF'
/root/liuli_art_train_code/.venv/lib/python3.10/site-packages
/root/miniconda3/envs/tripmusem/lib/python3.10/site-packages
EOF
.venvs/trainer/bin/pip install -i https://pypi.tuna.tsinghua.edu.cn/simple \
  "fastapi==0.109.0" "pydantic>=2.5.3,<3.0.0" "uvicorn[standard]<1.0.0" \
  "httpx>=0.27.0,<0.28.0"
```

`.pth` 两行顺序即优先级：研究 venv site-packages 在前、conda base 在后
（torch/transformers 实际位于 conda base，`.pth` 只读继承、不安装不重装）。
随后启动：

```bash
TRAINER_TOKEN_FILE=$PWD/config/trainer.token \
TRAINER_DATA_DIR=$PWD/data \
services/trainer/run_host.sh
```

runner 子进程默认用薄环境解释器（`.pth` 同样继承验证栈）；如需直连研究
venv 可 `TRAINER_PYTHON=/root/liuli_art_train_code/.venv/bin/python` 显式覆盖。
Web 容器侧设置 `TRAINER_URL=http://<宿主内网地址>:8077` 与相同 token（或
`TRAINER_TOKEN_FILE` 指向同一令牌文件的可读副本）。

> **主机薄环境的定位**：仅供隔离验证与降级运行。它没有容器的 OS 级
> 权限边界——进程以启动用户身份直接读写 `TRAINER_DATA_DIR`，因此
> **不要给它挂载/指向主库或正式数据根的写权限**；最小权限原则是
> 对 `training/{jobs,runs}` 可写、对 `training/{assets,versions,models}`
> 只读、对平台主库（app.db、凭据）不可读不可写。正式交付与日常运行
> 可采用 `services/trainer/Dockerfile` 的自包含镜像（不依赖研究环境），或本文末尾已部署的
> systemd 低权限文件系统沙箱；后者不是直接运行本节裸宿主启动器。

## Docker（GPU 就绪后再启用）

```bash
docker build -f services/trainer/Dockerfile -t liuli-expert-trainer:cuda12.8 .
# worker 只需要训练子树：输入只读、输出可写，绝不整棵挂 data/
#（整挂会把平台主库 app.db 与凭据暴露给 trainer 进程）
mkdir -p data/training/jobs data/training/runs
docker run -d --gpus all --network <web 所在私网> \
  -v $PWD/data/training/assets:/data/training/assets:ro \
  -v $PWD/data/training/versions:/data/training/versions:ro \
  -v $PWD/data/training/models:/data/training/models:ro \
  -v $PWD/data/training/jobs:/data/training/jobs:rw \
  -v $PWD/data/training/runs:/data/training/runs:rw \
  -v $PWD/config/trainer.token:/run/secrets/trainer_token:ro \
  -e TRAINER_DATA_DIR=/data \
  -e TRAINER_TOKEN_FILE=/run/secrets/trainer_token \
  liuli-expert-trainer:cuda12.8
```

不发布 `-p` 宿主端口；只让 web 容器经内网解析到它。CUDA 基础镜像 + transformers
4.57.6 + torchvision 0.23.0 与已验证主机组合一致，**不改动**
`liuli-expert-scorer:native-pt`（CPU torch 2.9.1 + transformers 4.57.3）。

## 生命周期语义

- 只有显式 `POST /v1/jobs` 才会创建/排队任务；无任何自动阈值触发。
- worker 重启时所有 queued/running/cancelling 记为 `interrupted`，**不自动恢复**；
  运行中的 runner 子进程经 `PR_SET_PDEATHSIG` 收到 SIGTERM 退出，不会成为孤儿。
- `POST /v1/jobs/{id}/cancel` 写 `cancel.requested` 标记并把状态置 `cancelling`；
  runner 按点自查退出，宽限后 SIGTERM、再 SIGKILL（只杀自己的进程组）。
  请求体可选地带**完整 TrainingJobSpec**：任务尚未被受理时（worker 无记录），
  worker 在锁内固化"取消墓碑"（state=cancelled + request.json + 标记），
  之后同 id 同 spec 的提交幂等返回该 cancelled、异 spec 提交 409、
  重启恢复也不会复活；已有记录时带 spec 必须与冻结一致（不一致 409）。
  Web 侧 `cancel_requested` 先落库并始终携带自身冻结 spec 调取消：
  只有收到 spec/id 匹配的 cancelled 回执才落本地终态；worker 不可达
  保持 `cancelling`，绝不假装取消完成。
- 终态取消是幂等 no-op，不再写标记。
- worker 报告 `succeeded` 但缺完整回执（如 cancel 响应的短记录）时，
  Web 不先落成功：拉取完整详情 → `validate_completed` → 登记后才算
  succeeded；产物缺失期间保持活动态继续同步。
- `last_state.pt` 断点存在但本阶段**无精确续训**；Web 的“重试”永远是新 job_id。

## Web 侧（/api/admin/training/*）

全部 `SingleAdmin`：`/recipes`（TrainingRecipe schema+默认值）、`/trainer`、
`/jobs`（列表/创建）、`/jobs/{id}`（含进度与报告指针）、`/jobs/{id}/cancel|log|report`。
创建仅接受已发布数据集 + `baseline-siglip2` 或 `siglip2_ordinal8_multisource`
家族且未删除/未标记删除的模型，Web 把 catalog 中的路径/SHA 冻结进 spec。
succeeded 后以 `validate_completed` 校验回执一次性登记 catalog（幂等，
`protected=0`、`state='evaluated'`），不做激活/删除；报告端点再经
`read_saved_report` 校验 SHA/身份后才回传，篡改→409。

## 正式部署（systemd 低权限沙箱，当前生效）

正式环境用 `services/trainer/liuli-expert-trainer.service`（已安装到
`/etc/systemd/system/`，`systemctl enable` 自启），不走 Docker GPU：
宿主 NVML 驱动/库版本不匹配使 `nvidia-smi` 与 `nvidia-container-cli`
都不可用，但宿主薄 venv（`.venvs/trainer`，torch 2.8.0+cu128）直接
走 CUDA driver 可用——不修驱动、不重启 Docker。

- 独立系统用户 `liuli-trainer`（nologin/nohome）；`User/Group` + `UMask=0077`
- `TemporaryFileSystem=/data:ro /root:ro /home:ro` 隐藏整棵主库/其他项目，
  再按白名单回挂：运行时三项（`.venvs/trainer`、研究栈 venv、conda env）
  + 源码四项（`contracts/`、`services/`、`app/__init__.py`、`app/common/`）
  只读；输入 `training/{assets,versions,models}` 只读；输出
  `training/{jobs,runs}` 可写（宿主目录属主 `liuli-trainer`）
- 令牌 `LoadCredential=trainer.token:config/trainer.token`（宿主文件
  600，服务内路径 `%d/trainer.token`）；`InaccessiblePaths` 隐藏
  docker.sock/containerd/dbus/systemd-private；GPU 不设 PrivateDevices
- 仅监听 Docker 网桥 `172.22.0.1:8077`，无公网端口；资源
  CPUQuota=800%、MemoryMax=32G、Nice=10、Restart=on-failure/5s、
  KillMode=control-group、TimeoutStopSec=45
- 沙箱实测证据（uid/导入/CUDA 小 tensor/RO/RW/隐藏/socket 阻断）：
  `/tmp/training_implementation/p4_review/control_plane_deploy/trainer_sandbox_probe.json`
