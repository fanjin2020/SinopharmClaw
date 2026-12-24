ARG BASE_IMAGE=python:3.12-alpine
FROM ${BASE_IMAGE}

# BASE_IMAGE 用于离线烟雾测试。 Python
# 高山图像。 缓存的高山衍生基座可以安装 Python.
RUN if ! command -v python >/dev/null 2>&1; then apk add --no-cache python3 && ln -sf /usr/bin/python3 /usr/bin/python; fi

COPY backend/packages/harness/sinopharm/community/aio_sandbox/network_proxy.py /opt/sinopharm-network-proxy.py

USER 65532:65532
CMD ["python", "/opt/sinopharm-network-proxy.py", "serve"]
