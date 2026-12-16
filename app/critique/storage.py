"""评语生成 SQLite 存储：任务、多模型结果与专家反馈。"""

from __future__ import annotations

import json
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

from app.critique.config import SLOTS_ORDER
from app.db import db_session, new_id, row_to_dict

_SCHEMA_LOCK = threading.Lock()
_INITIALIZED_DBS: set[str] = set()
_SLOT_RANK = {slot: idx for idx, slot in enumerate(SLOTS_ORDER)}

_DDL = """
CREATE TABLE IF NOT EXISTS critique_tasks (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    relpath TEXT NOT NULL,
    original_name TEXT NOT NULL,
    md5 TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS critique_results (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    slot TEXT NOT NULL,
    model_label TEXT NOT NULL,
    model_id TEXT NOT NULL,
    thinking_level TEXT NOT NULL DEFAULT '',
    prompt_used TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    content_md TEXT NOT NULL DEFAULT '',
    reasoning_text TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    latency_ms INTEGER,
    usage_json TEXT NOT NULL DEFAULT '{}',
    feedback_vote TEXT NOT NULL DEFAULT '',
    feedback_note TEXT NOT NULL DEFAULT '',
    feedback_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(task_id, slot),
    FOREIGN KEY(task_id) REFERENCES critique_tasks(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_critique_tasks_user
    ON critique_tasks(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_critique_results_task
    ON critique_results(task_id);
CREATE INDEX IF NOT EXISTS idx_critique_results_slot
    ON critique_results(slot, created_at DESC);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def init_schema() -> None:
    """按当前 DB_PATH 幂等建表（隔离测试切换 DB_PATH 后也会自动初始化）。"""
    import app.db as dbm

    key = str(dbm.DB_PATH.resolve())
    with _SCHEMA_LOCK:
        if key in _INITIALIZED_DBS and dbm.DB_PATH.exists():
            return
        with db_session() as conn:
            conn.executescript(_DDL)
        _INITIALIZED_DBS.add(key)


def _decode_result(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not row:
        return None
    raw_usage = row.pop("usage_json", "{}")
    try:
        usage = json.loads(raw_usage) if raw_usage else {}
    except ValueError:
        usage = {}
    row["usage"] = usage if isinstance(usage, dict) else {}
    return row


def _sort_results(results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return sorted(results, key=lambda r: (_SLOT_RANK.get(r["slot"], 99), r["slot"]))


def create_task(
    *,
    user_id: str,
    relpath: str,
    original_name: str,
    md5: str,
    slot_specs: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    init_schema()
    task_id = new_id("crt")
    stamp = _now()
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO critique_tasks (
                id, user_id, relpath, original_name, md5, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'running', ?, ?)
            """,
            (task_id, user_id, relpath, original_name, md5, stamp, stamp),
        )
        for spec in slot_specs:
            res_id = new_id("cres")
            conn.execute(
                """
                INSERT INTO critique_results (
                    id, task_id, slot, model_label, model_id, thinking_level,
                    prompt_used, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?, ?)
                """,
                (
                    res_id,
                    task_id,
                    spec["slot"],
                    spec["label"],
                    spec["model"],
                    spec["thinking_level"],
                    spec.get("prompt_used", ""),
                    stamp,
                    stamp,
                ),
            )
    task = get_task(task_id)
    if task is None:
        raise RuntimeError("创建评语生成任务失败")
    return task


def get_task(task_id: str) -> Optional[Dict[str, Any]]:
    init_schema()
    with db_session() as conn:
        row = conn.execute(
            "SELECT * FROM critique_tasks WHERE id = ?", (task_id,)
        ).fetchone()
        if row is None:
            return None
        task = row_to_dict(row) or {}
        res_rows = conn.execute(
            "SELECT * FROM critique_results WHERE task_id = ?", (task_id,)
        ).fetchall()
    results = [_decode_result(row_to_dict(r)) for r in res_rows if r is not None]
    task["results"] = _sort_results([r for r in results if r is not None])
    task["image_view_url"] = f"/media/critique/{task['id']}"
    return task


def list_tasks_by_user(
    user_id: str,
    limit: int = 20,
    offset: int = 0,
    slots: Optional[List[str]] = None,
) -> tuple[List[Dict[str, Any]], int]:
    init_schema()
    capped = max(1, min(100, int(limit)))
    skip = max(0, int(offset))
    clean_slots = [str(s).strip() for s in (slots or []) if str(s).strip()]
    where = "t.user_id = ?"
    params: List[Any] = [user_id]
    if clean_slots:
        slot_ph = ",".join("?" for _ in clean_slots)
        where += (
            f" AND EXISTS (SELECT 1 FROM critique_results r"
            f" WHERE r.task_id = t.id AND r.slot IN ({slot_ph}))"
        )
        params.extend(clean_slots)
    with db_session() as conn:
        total_row = conn.execute(
            f"SELECT COUNT(*) AS n FROM critique_tasks t WHERE {where}",
            params,
        ).fetchone()
        total = int((total_row["n"] if total_row else 0) or 0)
        task_rows = conn.execute(
            f"""
            SELECT t.* FROM critique_tasks t
            WHERE {where}
            ORDER BY t.created_at DESC
            LIMIT ? OFFSET ?
            """,
            [*params, capped, skip],
        ).fetchall()
        tasks = [row_to_dict(r) or {} for r in task_rows]
        if not tasks:
            return [], total
        ids = [t["id"] for t in tasks]
        placeholders = ",".join("?" for _ in ids)
        res_rows = conn.execute(
            f"""
            SELECT id, task_id, slot, model_label, model_id, thinking_level,
                   status, error, latency_ms, feedback_vote, feedback_note,
                   feedback_at, created_at, updated_at
            FROM critique_results
            WHERE task_id IN ({placeholders})
            """,
            ids,
        ).fetchall()
    by_task: Dict[str, List[Dict[str, Any]]] = {}
    for row in res_rows:
        item = row_to_dict(row)
        if item:
            by_task.setdefault(item["task_id"], []).append(item)
    for task in tasks:
        task["results"] = _sort_results(by_task.get(task["id"], []))
        task["image_view_url"] = f"/media/critique/{task['id']}"
        task.pop("relpath", None)
    return tasks, total


def update_result(
    result_id: str,
    *,
    status: str,
    content_md: str = "",
    reasoning_text: str = "",
    error: str = "",
    latency_ms: Optional[int] = None,
    usage: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    init_schema()
    stamp = _now()
    usage_json = json.dumps(usage or {}, ensure_ascii=False)
    with db_session() as conn:
        row = conn.execute(
            "SELECT task_id FROM critique_results WHERE id = ?", (result_id,)
        ).fetchone()
        if row is None:
            return None
        task_id = row["task_id"]
        conn.execute(
            """
            UPDATE critique_results
            SET status = ?, content_md = ?, reasoning_text = ?, error = ?,
                latency_ms = ?, usage_json = ?, updated_at = ?
            WHERE id = ?
            """,
            (status, content_md, reasoning_text, error, latency_ms, usage_json, stamp, result_id),
        )
        _refresh_task_status_locked(conn, task_id, stamp)
    return task_id


def _refresh_task_status_locked(conn, task_id: str, stamp: str) -> None:
    rows = conn.execute(
        "SELECT status FROM critique_results WHERE task_id = ?", (task_id,)
    ).fetchall()
    statuses = [r["status"] for r in rows]
    if not statuses or any(s == "running" for s in statuses):
        new_status = "running"
    elif all(s == "done" for s in statuses):
        new_status = "done"
    elif any(s == "done" for s in statuses):
        new_status = "partial"
    else:
        new_status = "failed"
    conn.execute(
        "UPDATE critique_tasks SET status = ?, updated_at = ? WHERE id = ?",
        (new_status, stamp, task_id),
    )


def reset_result_for_retry(
    *,
    task_id: str,
    slot: str,
    model_label: str,
    model_id: str,
    thinking_level: str,
    prompt_used: str,
) -> Dict[str, Any]:
    init_schema()
    stamp = _now()
    with db_session() as conn:
        existing = conn.execute(
            "SELECT id FROM critique_results WHERE task_id = ? AND slot = ?",
            (task_id, slot),
        ).fetchone()
        if existing:
            res_id = existing["id"]
            conn.execute(
                """
                UPDATE critique_results
                SET model_label = ?, model_id = ?, thinking_level = ?, prompt_used = ?,
                    status = 'running', content_md = '', reasoning_text = '', error = '',
                    latency_ms = NULL, usage_json = '{}', feedback_vote = '',
                    feedback_note = '', feedback_at = NULL, updated_at = ?
                WHERE id = ?
                """,
                (model_label, model_id, thinking_level, prompt_used, stamp, res_id),
            )
        else:
            res_id = new_id("cres")
            conn.execute(
                """
                INSERT INTO critique_results (
                    id, task_id, slot, model_label, model_id, thinking_level,
                    prompt_used, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?, ?)
                """,
                (res_id, task_id, slot, model_label, model_id, thinking_level,
                 prompt_used, stamp, stamp),
            )
        conn.execute(
            "UPDATE critique_tasks SET status = 'running', updated_at = ? WHERE id = ?",
            (stamp, task_id),
        )
        row = conn.execute(
            "SELECT * FROM critique_results WHERE id = ?", (res_id,)
        ).fetchone()
    return _decode_result(row_to_dict(row)) or {}


def set_result_feedback(
    result_id: str, *, user_id: str, vote: str, note: str
) -> Optional[Dict[str, Any]]:
    init_schema()
    stamp = _now()
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT critique_results.*, critique_tasks.user_id AS owner_id
            FROM critique_results
            JOIN critique_tasks ON critique_tasks.id = critique_results.task_id
            WHERE critique_results.id = ?
            """,
            (result_id,),
        ).fetchone()
        if row is None or row["owner_id"] != user_id:
            return None
        feedback_at = stamp if (vote or note) else None
        conn.execute(
            """
            UPDATE critique_results
            SET feedback_vote = ?, feedback_note = ?, feedback_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (vote, note, feedback_at, stamp, result_id),
        )
        updated = conn.execute(
            "SELECT * FROM critique_results WHERE id = ?", (result_id,)
        ).fetchone()
    return _decode_result(row_to_dict(updated))


def delete_task(task_id: str, *, user_id: str) -> Optional[Dict[str, Any]]:
    init_schema()
    with db_session() as conn:
        row = conn.execute(
            "SELECT * FROM critique_tasks WHERE id = ? AND user_id = ?",
            (task_id, user_id),
        ).fetchone()
        if row is None:
            return None
        payload = row_to_dict(row) or {}
        conn.execute("DELETE FROM critique_results WHERE task_id = ?", (task_id,))
        conn.execute("DELETE FROM critique_tasks WHERE id = ?", (task_id,))
    return payload


def recover_interrupted() -> int:
    """服务重启时把遗留的 running 评语结果标记为失败，避免前台永远转圈。"""
    init_schema()
    stamp = _now()
    with db_session() as conn:
        cur = conn.execute(
            """
            UPDATE critique_results
            SET status = 'failed', error = '服务重启导致生成中断，请点击重试', updated_at = ?
            WHERE status = 'running'
            """,
            (stamp,),
        )
        rows = conn.execute(
            "SELECT id FROM critique_tasks WHERE status = 'running'"
        ).fetchall()
        for row in rows:
            _refresh_task_status_locked(conn, row["id"], stamp)
        return int(cur.rowcount or 0)


def admin_overview(
    *, slot: Optional[str] = None, vote: Optional[str] = None, limit: int = 100
) -> Dict[str, Any]:
    init_schema()
    capped = max(1, min(500, int(limit)))
    with db_session() as conn:
        stat_rows = conn.execute(
            """
            SELECT
                slot,
                COUNT(*) AS total,
                SUM(CASE WHEN status = 'done' THEN 1 ELSE 0 END) AS done,
                SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed,
                SUM(CASE WHEN feedback_vote = 'up' THEN 1 ELSE 0 END) AS up_count,
                SUM(CASE WHEN feedback_vote = 'down' THEN 1 ELSE 0 END) AS down_count,
                ROUND(AVG(CASE WHEN status = 'done' THEN latency_ms END)) AS avg_latency_ms
            FROM critique_results
            GROUP BY slot
            """
        ).fetchall()

        where = ["1=1"]
        params: List[Any] = []
        if slot:
            where.append("r.slot = ?")
            params.append(slot)
        if vote in ("up", "down"):
            where.append("r.feedback_vote = ?")
            params.append(vote)
        elif vote == "any":
            where.append("(r.feedback_vote <> '' OR r.feedback_note <> '')")

        params.append(capped)
        recent_rows = conn.execute(
            f"""
            SELECT
                r.*,
                t.original_name,
                t.user_id,
                u.username
            FROM critique_results r
            JOIN critique_tasks t ON t.id = r.task_id
            LEFT JOIN users u ON u.id = t.user_id
            WHERE {' AND '.join(where)}
            ORDER BY r.created_at DESC
            LIMIT ?
            """,
            params,
        ).fetchall()

    stats_by_slot = {row["slot"]: row_to_dict(row) or {} for row in stat_rows}
    stats = []
    for s in SLOTS_ORDER:
        row = stats_by_slot.get(s) or {
            "slot": s,
            "total": 0,
            "done": 0,
            "failed": 0,
            "up_count": 0,
            "down_count": 0,
            "avg_latency_ms": None,
        }
        stats.append(row)

    recent = []
    for row in recent_rows:
        item = _decode_result(row_to_dict(row))
        if item:
            item["image_view_url"] = f"/media/critique/{item['task_id']}"
            recent.append(item)

    return {"stats": stats, "recent": recent}
