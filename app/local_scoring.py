"""兼容门面：HTTP 评分 CLI 兼容入口。

本地评分子进程实现早已移除，评分现在经独立 scorer HTTP 服务完成；
``python -m app.local_scoring`` 仍转发到 ``app.scoring.__main__.main``；
新代码请直接运行 ``python -m app.scoring``。
"""

import sys

from app.scoring.__main__ import main
from app.scoring.preflight import run_preflight
from app.scoring.runtime import run_local_evaluation

__all__ = ["main", "run_local_evaluation", "run_preflight"]

if __name__ == "__main__":
    sys.exit(main())
