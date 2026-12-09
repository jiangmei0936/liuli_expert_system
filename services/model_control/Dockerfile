# 受控部署执行器：唯一触 Docker socket 的服务；Web 永不挂 socket
ARG BASE_IMAGE=python:3.11-slim
FROM ${BASE_IMAGE}

WORKDIR /app

COPY services/model_control/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY app/common/ /app/app/common/
COPY contracts/ /app/contracts/
COPY services/model_control/ /app/services/model_control/

ENV MODEL_CONTROL_BIND=0.0.0.0 MODEL_CONTROL_PORT=8078
EXPOSE 8078

HEALTHCHECK --interval=15s --timeout=5s --retries=3 \
  CMD python -c "import json,os,urllib.request; \
r=urllib.request.Request('http://127.0.0.1:8078/v1/ready'); \
r.add_header('Authorization','Bearer '+open(os.environ['MODEL_CONTROL_TOKEN_FILE']).read().split()[0]); \
d=json.loads(urllib.request.urlopen(r,timeout=5).read()); \
exit(0 if d.get('ready') else 1)"

CMD ["uvicorn", "services.model_control.api:app", "--host", "0.0.0.0", "--port", "8078"]
