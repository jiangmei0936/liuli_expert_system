"""B0 基线导入命令行：加文件锁防并发，prepare 校验复制完成后 persist 原子落库。

仅显式调用运行：python -m app.training.bootstrap --manifest ... --checkpoint ...
--backbone ... --summary ... 。不加载 checkpoint 权重，不在启动流程中自动触发。
"""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import sys
from pathlib import Path

from app.config import DATA_DIR

logger = logging.getLogger("training.bootstrap")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.training.bootstrap",
        description="导入 SigLIP2 B0 基线：清单 + checkpoint + backbone 配置 + 原实验记录",
    )
    parser.add_argument("--manifest", required=True, type=Path, help="源 JSONL 清单")
    parser.add_argument("--checkpoint", required=True, type=Path, help="best.pt 检查点文件")
    parser.add_argument("--backbone", required=True, type=Path, help="backbone 配置目录")
    parser.add_argument("--summary", required=True, type=Path, help="原实验 summary.json")
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR, help="平台数据目录")
    parser.add_argument("--actor", default="bootstrap", help="审计操作者标识")
    parser.add_argument("--report", type=Path, default=None, help="可选 JSON 导入报告输出路径")
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = _parser().parse_args(argv)
    for flag, path in (
        ("--manifest", args.manifest), ("--checkpoint", args.checkpoint),
        ("--backbone", args.backbone), ("--summary", args.summary),
    ):
        if not path.exists():
            logger.error("%s 不存在：%s", flag, path)
            return 2
    data_dir = args.data_dir.resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    root = data_dir / "training"
    root.mkdir(parents=True, exist_ok=True)

    # 隔离数据目录必须同时隔离库文件：persist/catalog 走 app.db.DB_PATH，
    # 非默认 --data-dir 若不改写会写进正式库。仅本 CLI 进程内生效。
    from app import db

    db.DB_PATH = data_dir / "app.db"

    # 整个 prepare+persist 期间持锁，阻止并行导入重复复制 13k 原图。
    with open(root / ".bootstrap.lock", "w") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            logger.error("已有导入任务在进行：%s", root / ".bootstrap.lock")
            return 3

        from app.training.baseline.persist import persist
        from app.training.baseline.prepare import prepare

        def _progress(done: int, total: int, stage: str) -> None:
            logger.info("%s：%d/%d", stage, done, total)

        try:
            bundle = prepare(
                manifest=args.manifest, checkpoint=args.checkpoint,
                backbone=args.backbone, summary=args.summary,
                data_dir=data_dir, progress=_progress,
            )
            result = persist(bundle, actor_id=args.actor)
        except Exception as exc:
            logger.error("基线导入失败：%s", exc)
            return 1

    report = {
        "ok": True,
        "dataset_id": result["dataset_id"],
        "idempotent": result["idempotent"],
        "summary": bundle["dataset"]["summary"],
        "checkpoint_sha256": bundle["model"]["checkpoint_sha256"],
        "manifest_sha256": bundle["dataset"]["manifest_sha256"],
        "actor": args.actor,
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2))
        logger.info("导入报告已写入 %s", args.report)
    logger.info("基线导入%s完成：%s，图片 %d 张，可训练 %d 条",
                "（幂等跳过）" if result["idempotent"] else "",
                result["dataset_id"], report["summary"]["unique_images"], report["summary"]["eligible"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
