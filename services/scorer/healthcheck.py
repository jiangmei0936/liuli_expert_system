"""容器健康探针：GET 本机 /v1/ready，带可选 Bearer，不打印任何凭据。

退出码 0=ready，非 0=未就绪/不可达。仅用标准库。
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request


def _token() -> str:
    token = (os.environ.get("SCORER_API_TOKEN") or "").strip()
    if token:
        return token
    token_file = (os.environ.get("SCORER_API_TOKEN_FILE") or "").strip()
    if token_file:
        try:
            for line in open(token_file):
                line = line.strip()
                if line and not line.startswith("#"):
                    return line
        except OSError:
            return ""
    return ""


def main() -> int:
    # 端口固定 8011（Dockerfile uvicorn --port），不接受环境覆盖
    token = _token()
    req = urllib.request.Request("http://127.0.0.1:8011/v1/ready")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            if resp.status != 200:
                return 1
            body = json.loads(resp.read() or b"{}")
    except Exception:
        return 1
    return 0 if body.get("ready") else 1


if __name__ == "__main__":
    sys.exit(main())
