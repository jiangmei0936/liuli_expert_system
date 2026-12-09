"""评分 CLI：经 HTTP 评分服务执行，保留原信封协议供外部脚本使用。

用法::

    python -m app.scoring --image <绝对路径> --user-id <id> --output <临时 JSON>
    python -m app.scoring --preflight --output <临时 JSON>

评分结果只写进 ``--output`` 的 JSON 信封：``{"image_url": ..., "result": {...}}``；
失败时写 ``{"error": "Class: 摘要"}`` 并返回非零。stdout/stderr 只是日志，
不是结果协议，调用方不要把它们当结构化输出解析。本进程不加载模型/runtime，
评分由独立 scorer 服务执行。
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any, Dict

from app.common.redact import scrub
from app.scoring.preflight import run_preflight
from app.scoring.runtime import run_local_evaluation

logger = logging.getLogger("eval_image.scoring.cli")


def _bounded_error(exc: BaseException) -> str:
    message = scrub(str(exc) or exc.__class__.__name__)
    return f"{exc.__class__.__name__}: {message}"[:500]


def _write_output(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8"
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="app.scoring")
    parser.add_argument("--image", help="待评分图片的绝对路径")
    parser.add_argument("--user-id", default="local-scoring")
    parser.add_argument("--output", required=True, help="结果 JSON 信封写入路径")
    parser.add_argument(
        "--preflight",
        action="store_true",
        help="只做评分服务就绪检查，不评分",
    )
    args = parser.parse_args(argv)
    out_path = Path(args.output)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        if args.preflight:
            payload = {"preflight": run_preflight()}
        else:
            if not args.image:
                parser.error("--preflight 以外必须提供 --image")
            image_url, result = run_local_evaluation(
                Path(args.image).resolve(), user_id=args.user_id
            )
            payload = {"image_url": image_url, "result": result}
    except Exception as exc:
        logger.error("[ScoringCLI] failed: %s", _bounded_error(exc))
        try:
            _write_output(out_path, {"error": _bounded_error(exc)})
        except OSError:
            pass
        return 1

    _write_output(out_path, payload)
    return 0


if __name__ == "__main__":
    sys.exit(main())
