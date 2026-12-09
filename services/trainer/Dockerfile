# 独立训练 worker 镜像：常驻 FastAPI 队列守护，按 job_id 逐个子进程拉起
# services/trainer/runner.py CLI。与 CPU 原生评分镜像完全分离：
# 本镜像用 CUDA 基础镜像 + transformers 4.57.6（Siglip2），不改 native-pt。
# 权重/数据由 compose 只读或数据卷挂载（/data → TRAINER_DATA_DIR），不进构建上下文。
# 注意：当前宿主的 Docker GPU 探测因 NVML 异常不可用（需基础设施层修复），
# 在修复前请使用 services/trainer/run_host.sh 的主机独立运行方案。
ARG TRAINER_BASE_IMAGE=docker.1ms.run/pytorch/pytorch:2.8.0-cuda12.8-cudnn9-runtime
FROM ${TRAINER_BASE_IMAGE}

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple/
ARG PIP_TRUSTED_HOST=pypi.tuna.tsinghua.edu.cn

ENV PIP_NO_CACHE_DIR=1 \
    PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_TRUSTED_HOST=${PIP_TRUSTED_HOST} \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/srv

WORKDIR /srv

COPY services/trainer/requirements.txt .
RUN pip install --proxy "" --index-url ${PIP_INDEX_URL} --trusted-host ${PIP_TRUSTED_HOST} \
        --upgrade pip \
    && pip install --proxy "" --index-url ${PIP_INDEX_URL} --trusted-host ${PIP_TRUSTED_HOST} \
        -r requirements.txt

COPY contracts ./contracts
COPY services/__init__.py ./services/__init__.py
COPY services/trainer ./services/trainer
COPY services/art_model ./services/art_model
COPY app/__init__.py ./app/__init__.py
COPY app/common ./app/common

ENV TRAINER_DATA_DIR=/data \
    TRAINER_BIND=0.0.0.0 \
    TRAINER_PORT=8077

# 存活探针走带 Bearer 的 /v1/ready；令牌经 TRAINER_TOKEN_FILE 挂载，服务只跑私网网桥
HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
    CMD ["python", "services/trainer/healthcheck.py"]

# 单进程守护：runner 由 worker 逐个以子进程拉起，不在 API 进程内加载 torch
CMD ["uvicorn", "services.trainer.api:app", "--host", "0.0.0.0", "--port", "8077", \
     "--workers", "1", "--timeout-graceful-shutdown", "30"]
