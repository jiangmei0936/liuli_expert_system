"""容器健康探针：GET 本机 /v1/ready，带 Bearer（从 TRAINER_TOKEN_FILE 读）。

退出码 0=ready，非 0=未就绪/不可达/鉴权失败。仅用标准库，不打印凭据。
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path


def _token() -> str:
    path = os.environ.get("TRAINER_TOKEN_FILE", "")
    if not path:
        return ""
    try:
        for line in Path(path).read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                return line
    except OSError:
        pass
    return ""


def main() -> int:
    port = int(os.environ.get("TRAINER_PORT", "8077"))
    token = _token()
    if not token:
        return 1
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/ready")
    req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            if resp.status != 200:
                return 1
            body = json.loads(resp.read() or b"{}")
    except Exception:
        return 1
    return 0 if body.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
