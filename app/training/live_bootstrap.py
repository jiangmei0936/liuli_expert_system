"""登记现有线上评分服务为训练侧部署来源的机械 CLI。

只登记与回填：探测 ``/v1/ready`` 拿到的模型身份 + 管理员提供的真实激活时间写入
``training_deployments``，再把历史审判按已知偏移回填来源。绝不写活动端点配置、
不启动模型或评分任务，不打印任何私有环境值。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="app.training.live_bootstrap",
        description="登记现有评分服务为训练部署来源（不切换线上模型）",
    )
    parser.add_argument("--url", required=True, help="现有评分服务地址，将探测 /v1/ready")
    parser.add_argument(
        "--activated-at", required=True,
        help="部署真实激活时间，ISO8601 且必须带时区，例如 2026-11-14T10:35:36.12140848Z",
    )
    parser.add_argument(
        "--legacy-offset", default="+00:00",
        help="历史审判记录相对 UTC 的固定偏移（默认 +00:00）",
    )
    parser.add_argument("--report", default=None, help="可选：把登记结果写成 JSON 报告")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # 迁移会读 score_items.prediction_id：先确保平台库与训练侧 schema 就绪
    from app import db

    db.init_db()
    # 延迟导入：CLI 是独立进程，不拉起 uvicorn
    from app.scoring import endpoints
    from app.training import deployments, migration

    try:
        service_url = endpoints.normalize_service_url(args.url)
        ready = endpoints.fetch_readiness(service_url)
    except Exception as exc:
        print(f"评分服务探测失败：{exc}", file=sys.stderr)
        return 1
    try:
        deployment = deployments.register_existing(
            model_id=ready.model.id,
            model_version=ready.model.version,
            service_url=service_url,
            activated_at=args.activated_at,
        )
        migrated = migration.migrate_current(deployment, legacy_offset=args.legacy_offset)
    except Exception as exc:
        print(f"部署登记失败：{exc}", file=sys.stderr)
        return 1
    result = {
        "ok": True,
        "deployment": deployment,
        "migrated": migrated,
    }
    if args.report:
        path = Path(args.report)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(f"登记报告已写入 {path}")
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
