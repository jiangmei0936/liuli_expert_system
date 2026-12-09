# 独立评分服务镜像：常驻原生 .pt 推理后端，按 v1 契约提供 /v1/score。
# 本地 CLIP 评分模型，无 provider / OSS / runtime 依赖；权重与 backbone 配置
# 由 compose 只读挂载（./data/scorer/model → /models），不进构建上下文。
ARG PYTHON_BASE_IMAGE=docker.1ms.run/library/python:3.12-slim
FROM ${PYTHON_BASE_IMAGE}

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple/
ARG PIP_TRUSTED_HOST=pypi.tuna.tsinghua.edu.cn
# torch 走阿里云 pytorch-wheels 静态源（--find-links），依赖仍走清华源

ENV PIP_NO_CACHE_DIR=1 \
    PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_TRUSTED_HOST=${PIP_TRUSTED_HOST} \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/srv

WORKDIR /srv

COPY services/scorer/requirements.txt .
COPY services/scorer/requirements-model.txt .
RUN pip install --proxy "" --index-url ${PIP_INDEX_URL} --trusted-host ${PIP_TRUSTED_HOST} \
        --upgrade pip \
    && pip install --proxy "" --index-url ${PIP_INDEX_URL} --trusted-host ${PIP_TRUSTED_HOST} \
        -r requirements.txt \
    && pip install --proxy "" --index-url ${PIP_INDEX_URL} --trusted-host ${PIP_TRUSTED_HOST} \
        --find-links https://mirrors.aliyun.com/pytorch-wheels/cpu/ \
        -r requirements-model.txt

COPY contracts ./contracts
COPY services/__init__.py ./services/__init__.py
COPY services/scorer ./services/scorer
COPY app/__init__.py ./app/__init__.py
COPY app/common ./app/common

ENV SCORER_CHECKPOINT=/models/best.pt \
    SCORER_BACKBONE=/models/backbone

# 就绪探针走 /v1/ready（含 Bearer），不给宿主端口
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD ["python", "services/scorer/healthcheck.py"]

# 单 worker 常驻：评分模型只加载一份；优雅关停留出在途评分时间
CMD ["uvicorn", "services.scorer.api:create_app", "--factory", \
     "--host", "0.0.0.0", "--port", "8011", "--workers", "1", \
     "--timeout-graceful-shutdown", "900"]
