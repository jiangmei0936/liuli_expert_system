ARG PYTHON_BASE_IMAGE=docker.1ms.run/library/python:3.12-slim
FROM ${PYTHON_BASE_IMAGE}

ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple/
ARG PIP_TRUSTED_HOST=pypi.tuna.tsinghua.edu.cn

ENV PIP_NO_CACHE_DIR=1 \
    PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_TRUSTED_HOST=${PIP_TRUSTED_HOST} \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/opt/eval_debug

WORKDIR /opt/eval_debug

RUN if [ -f /etc/apt/sources.list.d/debian.sources ]; then \
        sed -i 's|deb.debian.org|mirrors.aliyun.com|g' /etc/apt/sources.list.d/debian.sources; \
    else \
        sed -i 's|deb.debian.org|mirrors.aliyun.com|g' /etc/apt/sources.list; \
    fi \
    && apt-get -o Acquire::http::Proxy=DIRECT -o Acquire::https::Proxy=DIRECT update \
    && apt-get -o Acquire::http::Proxy=DIRECT -o Acquire::https::Proxy=DIRECT install -y --no-install-recommends \
        curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --proxy "" --index-url ${PIP_INDEX_URL} --trusted-host ${PIP_TRUSTED_HOST} \
        --upgrade pip \
    && pip install --proxy "" --index-url ${PIP_INDEX_URL} --trusted-host ${PIP_TRUSTED_HOST} \
        -r requirements.txt

COPY app ./app
COPY contracts ./contracts
COPY static ./static
# 评画 runtime/生图执行已移除：评分走独立 scorer 服务（services/scorer/Dockerfile）

RUN mkdir -p /opt/eval_debug/data

EXPOSE 8766

HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD curl -f http://localhost:8766/api/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8766"]
