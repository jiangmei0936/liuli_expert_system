"""SQLite 存储：用户、作品、评价、任务，以及 AI 评分与人工审判。"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from app.config import DB_PATH, SESSION_DAYS, ensure_dirs

_lock = threading.RLock()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def connect() -> sqlite3.Connection:
    ensure_dirs()
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def db_session() -> Iterator[sqlite3.Connection]:
    with _lock:
        conn = connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def init_db() -> None:
    with db_session() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS items (
                id TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                kind TEXT NOT NULL,
                status TEXT NOT NULL,
                uploader_user_id TEXT,
                original_relpath TEXT NOT NULL,
                generated_relpath TEXT,
                original_name TEXT,
                category TEXT NOT NULL,
                subcategory TEXT NOT NULL,
                custom_prompt TEXT NOT NULL DEFAULT '',
                error TEXT,
                metadata_json TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS evaluations (
                id TEXT PRIMARY KEY,
                item_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                score_band TEXT NOT NULL,
                comment TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(item_id, user_id),
                FOREIGN KEY(item_id) REFERENCES items(id),
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                item_id TEXT NOT NULL,
                user_id TEXT,
                status TEXT NOT NULL,
                error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(item_id) REFERENCES items(id)
            );
            CREATE TABLE IF NOT EXISTS score_items (
                id TEXT PRIMARY KEY,
                batch_date TEXT NOT NULL,
                relpath TEXT NOT NULL,
                original_name TEXT NOT NULL,
                md5 TEXT,
                status TEXT NOT NULL,
                error TEXT,
                image_url TEXT,
                art_type TEXT NOT NULL DEFAULT '',
                art_type_cn TEXT NOT NULL DEFAULT '',
                detail_type TEXT NOT NULL DEFAULT '',
                ai_score_total REAL,
                ai_score_label TEXT NOT NULL DEFAULT '',
                ai_grade TEXT NOT NULL DEFAULT '',
                ai_comment TEXT NOT NULL DEFAULT '',
                ai_card_json TEXT,
                uploader_user_id TEXT,
                scored_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS score_reviews (
                id TEXT PRIMARY KEY,
                item_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                score_verdict TEXT NOT NULL,
                score_label_fixed TEXT NOT NULL DEFAULT '',
                score_value_fixed REAL,
                score_reason TEXT NOT NULL DEFAULT '',
                comment_verdict TEXT NOT NULL,
                comment_fixed TEXT NOT NULL DEFAULT '',
                comment_reason TEXT NOT NULL DEFAULT '',
                ai_score_total REAL,
                ai_score_label TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(item_id, user_id),
                FOREIGN KEY(item_id) REFERENCES score_items(id),
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS source_scores (
                image_id TEXT NOT NULL,
                scorer TEXT NOT NULL,
                score_band TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (image_id, scorer),
                FOREIGN KEY(image_id) REFERENCES score_items(id)
            );
            CREATE TABLE IF NOT EXISTS source_score_conflicts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                image_id TEXT NOT NULL,
                scorer TEXT NOT NULL,
                old_band TEXT NOT NULL DEFAULT '',
                new_band TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_items_status ON items(status, created_at);
            CREATE INDEX IF NOT EXISTS idx_evals_user ON evaluations(user_id, item_id);
            CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
            CREATE INDEX IF NOT EXISTS idx_score_items_status
                ON score_items(status, created_at);
            CREATE INDEX IF NOT EXISTS idx_score_items_batch
                ON score_items(batch_date, created_at);
            CREATE INDEX IF NOT EXISTS idx_score_reviews_user
                ON score_reviews(user_id, item_id);
            """
        )
        _ensure_column(conn, "users", "is_admin", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "users", "disabled", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "items", "batch_date", "TEXT")
        # 老会话没有 scope，一律当作前台专家会话，管理员需要重新从 /admin 登录
        _ensure_column(conn, "sessions", "scope", "TEXT NOT NULL DEFAULT 'user'")
        # 专家审判队列权重：Excel 专家反馈分越高越靠前
        _ensure_column(conn, "score_items", "sort_weight", "REAL NOT NULL DEFAULT 0")
        # 训练侧 AI 预测溯源：指向最近一次评分生成的 training_predictions 快照
        _ensure_column(conn, "score_items", "prediction_id", "TEXT")
        # 分档版本：旧审判档与 Siglip2 八档按条目各自记录，跨档指标不混算
        _ensure_column(conn, "score_items", "ai_score_band_schema",
                       "TEXT NOT NULL DEFAULT 'legacy_review_bands_v1'")
        _ensure_column(conn, "score_reviews", "ai_score_band_schema",
                       "TEXT NOT NULL DEFAULT 'legacy_review_bands_v1'")
        # 去重用内容指纹：送评时算 md5 存此列；存量图由一次性脚本回填
        _ensure_column(conn, "score_items", "md5", "TEXT")
        # 来源分数：目录来源（作业/考试/成都/训练数据）+ 来源科目（画种）
        _ensure_column(conn, "score_items", "source", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "score_items", "subject", "TEXT NOT NULL DEFAULT ''")
        # 移除已废弃的 reviewable 字段（筛选已前置到送评前，不再需要评分后门控）
        _drop_column(conn, "score_items", "reviewable")
    # 训练侧与评语生成元数据表随平台库一起初始化；函数内延迟导入避免循环依赖
    from app.critique.storage import init_schema as init_critique_schema
    from app.training.storage import init_schema as init_training_schema

    init_training_schema()
    init_critique_schema()


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def _drop_column(conn: sqlite3.Connection, table: str, column: str) -> None:
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column in existing:
        conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")


def row_to_dict(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def create_user(
    username: str, password_hash: str, *, is_admin: bool = False
) -> Dict[str, Any]:
    user_id = new_id("usr")
    created = _now()
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO users (id, username, password_hash, created_at, is_admin, disabled)
            VALUES (?, ?, ?, ?, ?, 0)
            """,
            (user_id, username, password_hash, created, 1 if is_admin else 0),
        )
    return {
        "id": user_id,
        "username": username,
        "created_at": created,
        "is_admin": 1 if is_admin else 0,
        "disabled": 0,
    }


def get_user_by_username(username: str) -> Optional[Dict[str, Any]]:
    with db_session() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE username = ?", (username,)
        ).fetchone()
    return row_to_dict(row)


def get_user_by_id(user_id: str) -> Optional[Dict[str, Any]]:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return row_to_dict(row)


def create_session(user_id: str, token: str, scope: str = "user") -> None:
    expires = (datetime.now() + timedelta(days=SESSION_DAYS)).isoformat(timespec="seconds")
    with db_session() as conn:
        conn.execute(
            "INSERT INTO sessions (token, user_id, expires_at, scope) VALUES (?, ?, ?, ?)",
            (token, user_id, expires, scope),
        )


def get_session_user(token: str, scope: str = "user") -> Optional[Dict[str, Any]]:
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT users.* FROM sessions
            JOIN users ON users.id = sessions.user_id
            WHERE sessions.token = ? AND sessions.expires_at > ? AND sessions.scope = ?
            """,
            (token, _now(), scope),
        ).fetchone()
    return row_to_dict(row)


def delete_session(token: str) -> None:
    with db_session() as conn:
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))


def delete_user_sessions(user_id: str) -> None:
    """改密码、停用、降权后立刻把该账号的在线会话全部踢掉。"""
    with db_session() as conn:
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))


def create_item(
    *,
    source: str,
    kind: str,
    uploader_user_id: Optional[str],
    original_relpath: str,
    original_name: str,
    category: str,
    subcategory: str,
    custom_prompt: str,
    status: str = "generating",
    batch_date: Optional[str] = None,
) -> Dict[str, Any]:
    item_id = new_id("img")
    stamp = _now()
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO items (
                id, source, kind, status, uploader_user_id,
                original_relpath, generated_relpath, original_name,
                category, subcategory, custom_prompt, batch_date, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item_id,
                source,
                kind,
                status,
                uploader_user_id,
                original_relpath,
                original_name,
                category,
                subcategory,
                custom_prompt or "",
                batch_date or stamp[:10],
                stamp,
                stamp,
            ),
        )
    item = get_item(item_id)
    if item is None:
        raise RuntimeError("创建作品记录失败")
    return item


def get_item(item_id: str) -> Optional[Dict[str, Any]]:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    return _decorate_item(row_to_dict(row))


def update_item(item_id: str, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = _now()
    assignments = ", ".join(f"{key} = ?" for key in fields)
    values = list(fields.values()) + [item_id]
    with db_session() as conn:
        conn.execute(f"UPDATE items SET {assignments} WHERE id = ?", values)


def list_items() -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT * FROM items
            WHERE status IN ('pending', 'generating', 'ready', 'failed')
            ORDER BY created_at DESC
            """
        ).fetchall()
    return [_decorate_item(row_to_dict(row)) for row in rows if row is not None]


def next_pending_item() -> Optional[Dict[str, Any]]:
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT * FROM items
            WHERE status = 'pending' AND kind IN ('generate', 'repaint')
            ORDER BY created_at ASC
            LIMIT 1
            """
        ).fetchone()
    return _decorate_item(row_to_dict(row))


def reset_interrupted_generating() -> int:
    """进程被重启时，出图中途的条目回到排队，让 seed-gen 循环接着跑。"""
    with db_session() as conn:
        cur = conn.execute(
            """
            UPDATE items
            SET status = 'pending', error = NULL, updated_at = ?
            WHERE status = 'generating' AND generated_relpath IS NULL
            """,
            (_now(),),
        )
        return int(cur.rowcount or 0)


def _unlink_relpath(relpath: Optional[str]) -> None:
    if not relpath:
        return
    try:
        path = data_file(relpath)
    except ValueError:
        return
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


def delete_item(item_id: str) -> Optional[Dict[str, Any]]:
    """删生图条目：评价、任务、原图和生成图一起清掉。"""
    item = get_item(item_id)
    if not item:
        return None
    with db_session() as conn:
        evaluations = conn.execute(
            "SELECT COUNT(*) AS n FROM evaluations WHERE item_id = ?", (item_id,)
        ).fetchone()["n"]
        conn.execute("DELETE FROM evaluations WHERE item_id = ?", (item_id,))
        conn.execute("DELETE FROM jobs WHERE item_id = ?", (item_id,))
        conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
    _unlink_relpath(item.get("original_relpath"))
    _unlink_relpath(item.get("generated_relpath"))
    return {"id": item_id, "evaluations": evaluations}


def item_exists_for_original(original_name: str, kind: str) -> bool:
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT id FROM items
            WHERE original_name = ? AND kind = ? AND status IN ('pending', 'generating', 'ready', 'failed')
            LIMIT 1
            """,
            (original_name, kind),
        ).fetchone()
    return row is not None


def create_job(item_id: str, user_id: Optional[str]) -> Dict[str, Any]:
    job_id = new_id("job")
    stamp = _now()
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO jobs (id, item_id, user_id, status, created_at, updated_at)
            VALUES (?, ?, ?, 'queued', ?, ?)
            """,
            (job_id, item_id, user_id, stamp, stamp),
        )
    job = get_job(job_id)
    if job is None:
        raise RuntimeError("创建任务失败")
    return job


def get_job(job_id: str) -> Optional[Dict[str, Any]]:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return row_to_dict(row)


def update_job(job_id: str, **fields: Any) -> None:
    fields["updated_at"] = _now()
    assignments = ", ".join(f"{key} = ?" for key in fields)
    values = list(fields.values()) + [job_id]
    with db_session() as conn:
        conn.execute(f"UPDATE jobs SET {assignments} WHERE id = ?", values)


def upsert_evaluation(
    item_id: str, user_id: str, score_band: str, comment: str
) -> Dict[str, Any]:
    stamp = _now()
    with db_session() as conn:
        existing = conn.execute(
            "SELECT id, created_at FROM evaluations WHERE item_id = ? AND user_id = ?",
            (item_id, user_id),
        ).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE evaluations
                SET score_band = ?, comment = ?, updated_at = ?
                WHERE id = ?
                """,
                (score_band, comment, stamp, existing["id"]),
            )
            eval_id = existing["id"]
            created_at = existing["created_at"]
        else:
            eval_id = new_id("ev")
            created_at = stamp
            conn.execute(
                """
                INSERT INTO evaluations (
                    id, item_id, user_id, score_band, comment, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (eval_id, item_id, user_id, score_band, comment, created_at, stamp),
            )
    return {
        "id": eval_id,
        "item_id": item_id,
        "user_id": user_id,
        "score_band": score_band,
        "comment": comment,
        "created_at": created_at,
        "updated_at": stamp,
    }


def evaluations_by_user(user_id: str) -> Dict[str, Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            "SELECT * FROM evaluations WHERE user_id = ?", (user_id,)
        ).fetchall()
    result: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        payload = row_to_dict(row)
        if payload:
            result[payload["item_id"]] = payload
    return result


def public_user(user: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": user["id"],
        "username": user["username"],
        "created_at": user["created_at"],
        "is_admin": bool(user.get("is_admin")),
        "disabled": bool(user.get("disabled")),
    }


def list_users(*, include_admins: bool = True) -> List[Dict[str, Any]]:
    query = "SELECT * FROM users"
    if not include_admins:
        query += " WHERE is_admin = 0"
    query += " ORDER BY created_at ASC"
    with db_session() as conn:
        rows = conn.execute(query).fetchall()
    return [public_user(row_to_dict(row) or {}) for row in rows]


def update_user_password(user_id: str, password_hash: str) -> None:
    with db_session() as conn:
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?", (password_hash, user_id)
        )


def set_user_disabled(user_id: str, disabled: bool) -> None:
    with db_session() as conn:
        conn.execute(
            "UPDATE users SET disabled = ? WHERE id = ?", (1 if disabled else 0, user_id)
        )


def delete_user(user_id: str) -> Dict[str, int]:
    """连同该账号的审判与评价一起删除，统计里也就不会再出现这个人。"""
    with db_session() as conn:
        reviews = conn.execute(
            "SELECT COUNT(*) AS n FROM score_reviews WHERE user_id = ?", (user_id,)
        ).fetchone()["n"]
        evaluations = conn.execute(
            "SELECT COUNT(*) AS n FROM evaluations WHERE user_id = ?", (user_id,)
        ).fetchone()["n"]
        conn.execute("DELETE FROM score_reviews WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM evaluations WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    return {"score_reviews": reviews, "evaluations": evaluations}


def sync_admin_flags(usernames: set) -> None:
    """按白名单刷新 is_admin，白名单外的账号一律降权并踢掉其后台会话。"""
    with db_session() as conn:
        conn.execute("UPDATE users SET is_admin = 0 WHERE is_admin = 1")
        for name in usernames:
            conn.execute("UPDATE users SET is_admin = 1 WHERE username = ?", (name,))
        # 降权的人可能还握着后台 Cookie；被提升的人也不该保留前台会话
        conn.execute(
            """
            DELETE FROM sessions WHERE (scope = 'admin' AND user_id IN
                (SELECT id FROM users WHERE is_admin = 0))
               OR (scope = 'user' AND user_id IN
                (SELECT id FROM users WHERE is_admin = 1))
            """
        )


# ── AI 评分条目 ──────────────────────────────────────────────


def create_score_item(
    *,
    batch_date: str,
    relpath: str,
    original_name: str,
    uploader_user_id: Optional[str],
    status: str = "pending",
    review_category: str = "",
    md5: Optional[str] = None,
    source: str = "",
    subject: str = "",
) -> Dict[str, Any]:
    item_id = new_id("sc")
    stamp = _now()
    with db_session() as conn:
        # 画种与建库同一事务写入：worker 认领时分类已定，无元数据竞态
        conn.execute(
            """
            INSERT INTO score_items (
                id, batch_date, relpath, original_name, md5, status,
                uploader_user_id, created_at, updated_at, art_type_cn,
                source, subject
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (item_id, batch_date, relpath, original_name, md5, status,
             uploader_user_id, stamp, stamp, review_category,
             source, subject),
        )
    item = get_score_item(item_id)
    if item is None:
        raise RuntimeError("创建评分条目失败")
    return item


def get_score_item(item_id: str) -> Optional[Dict[str, Any]]:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM score_items WHERE id = ?", (item_id,)).fetchone()
    return _decorate_score_item(row_to_dict(row))


def upsert_source_score(image_id: str, scorer: str, score_band: str) -> str:
    """写入来源分数，处理同一评分者不同分的冲突。

    返回 'inserted'（新增）/ 'skipped'（已有且一致）/ 'conflict'（已有但不同，旧分保留、新分进冲突表）。
    """
    with db_session() as conn:
        row = conn.execute(
            "SELECT score_band FROM source_scores WHERE image_id = ? AND scorer = ?",
            (image_id, scorer),
        ).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO source_scores (image_id, scorer, score_band) VALUES (?, ?, ?)",
                (image_id, scorer, score_band),
            )
            return "inserted"
        old_band = row["score_band"]
        if old_band == score_band:
            return "skipped"
        conn.execute(
            "INSERT INTO source_score_conflicts "
            "(image_id, scorer, old_band, new_band, created_at) VALUES (?, ?, ?, ?, ?)",
            (image_id, scorer, old_band, score_band, _now()),
        )
        return "conflict"


def list_source_scores() -> List[Dict[str, Any]]:
    """所有来源分数（image_id, scorer, score_band）。"""
    with db_session() as conn:
        rows = conn.execute("SELECT image_id, scorer, score_band FROM source_scores").fetchall()
    return [row_to_dict(row) or {} for row in rows]


def source_scores_map() -> Dict[str, Tuple[str, str]]:
    """{image_id: (scorer, score_band)}，供推送兜底用。

    一张图至多一个评分者时直接映射；将来若一张图有多评分者，按 SOURCE_SCORER_PRIORITY
    保留优先级最高的一位。
    """
    from app.config import SOURCE_SCORER_PRIORITY

    with db_session() as conn:
        rows = conn.execute("SELECT image_id, scorer, score_band FROM source_scores").fetchall()
    rank_of = {name: i for i, name in enumerate(SOURCE_SCORER_PRIORITY)}
    result: Dict[str, Tuple[str, str]] = {}
    best_rank: Dict[str, int] = {}
    for r in rows:
        scorer = r["scorer"]
        if scorer not in rank_of:  # 排除优先级名单外的评分者（如 zeyuan）
            continue
        iid = r["image_id"]
        band = r["score_band"] or ""
        rank = rank_of[scorer]
        if iid not in result or rank < best_rank[iid]:
            result[iid] = (scorer, band)
            best_rank[iid] = rank
    return result


_SCORE_AI_FIELDS = {"ai_card_json", "ai_score_total", "ai_score_label",
                    "ai_score_band_schema"}


def update_score_item(item_id: str, **fields: Any) -> None:
    if not fields:
        return
    with db_session() as conn:
        # AI 输出与条目更新必须在同一事务里生成不可变预测快照；
        # 没有完整 ready 输出的部分 AI 字段更新则清掉溯源，避免悬挂旧预测。
        ai_keys = _SCORE_AI_FIELDS & fields.keys()
        if fields.get("status") == "ready" and ai_keys:
            from app.training import predictions

            predictions.record(conn, item_id, fields)
        elif ai_keys:
            fields["prediction_id"] = None
        fields["updated_at"] = _now()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        values = list(fields.values()) + [item_id]
        conn.execute(f"UPDATE score_items SET {assignments} WHERE id = ?", values)


def set_score_item_category(item_id: str, category: str) -> bool:
    """单条受保护 UPDATE 指派画种：scoring 中条目拒绝（避免与 worker 的
    读旧值-写回竞态吞掉人工指派）。返回是否实际写入一行。"""
    with db_session() as conn:
        cursor = conn.execute(
            "UPDATE score_items SET art_type_cn = ?, updated_at = ? "
            "WHERE id = ? AND status <> 'scoring'",
            (category, _now(), item_id),
        )
    return cursor.rowcount == 1


def delete_score_item(item_id: str) -> Optional[Dict[str, Any]]:
    """删评分图：审判记录和本地原图一起清掉。"""
    item = get_score_item(item_id)
    if not item:
        return None
    with db_session() as conn:
        reviews = conn.execute(
            "SELECT COUNT(*) AS n FROM score_reviews WHERE item_id = ?", (item_id,)
        ).fetchone()["n"]
        conn.execute("DELETE FROM score_reviews WHERE item_id = ?", (item_id,))
        conn.execute("DELETE FROM score_items WHERE id = ?", (item_id,))
    _unlink_relpath(item.get("relpath"))
    return {"id": item_id, "score_reviews": reviews}


def clear_score_reviews(item_id: str) -> int:
    """清空某条目的专家审判（退回重评用）：重评后旧分数不再被拉回。"""
    with db_session() as conn:
        cur = conn.execute("DELETE FROM score_reviews WHERE item_id = ?", (item_id,))
        return int(cur.rowcount or 0)


def list_score_items(
    batch_date: Optional[str] = None, *, with_card: bool = False
) -> List[Dict[str, Any]]:
    """列表和统计都不需要完整评分卡，默认跳过 ai_card_json（几 KB / 条，最占体积）。"""
    columns = "*" if with_card else (
        "id, batch_date, relpath, original_name, md5, status, error, art_type, art_type_cn, "
        "detail_type, ai_score_total, ai_score_label, ai_grade, ai_comment, "
        "uploader_user_id, scored_at, created_at, updated_at, sort_weight, "
        "prediction_id, ai_score_band_schema"
    )
    query = f"SELECT {columns} FROM score_items"
    params: List[Any] = []
    if batch_date:
        query += " WHERE batch_date = ?"
        params.append(batch_date)
    # 最新优先：批次新的靠前，同批次按入库时间（缺档优先在 pick_pending 里做稳定排序）
    query += " ORDER BY batch_date DESC, created_at ASC"
    with db_session() as conn:
        rows = conn.execute(query, params).fetchall()
    if not with_card:
        return [row_to_dict(row) or {} for row in rows]
    return [_decorate_score_item(row_to_dict(row)) for row in rows if row is not None]


def claim_pending_score_item() -> Optional[Dict[str, Any]]:
    """原子取一条待评分条目并标记为 scoring，避免多 worker 抢同一张。"""
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT * FROM score_items
            WHERE status = 'pending'
            ORDER BY created_at ASC
            LIMIT 1
            """
        ).fetchone()
        if row is None:
            return None
        item = row_to_dict(row)
        cur = conn.execute(
            """
            UPDATE score_items
            SET status = 'scoring', error = NULL, updated_at = ?
            WHERE id = ? AND status = 'pending'
            """,
            (_now(), item["id"]),
        )
        if int(cur.rowcount or 0) != 1:
            return None
    return _decorate_score_item(item)


def reset_interrupted_scoring() -> int:
    """重启会杀掉正在调线上接口的 worker；scoring 必须退回 pending，否则会永远卡死。"""
    with db_session() as conn:
        cur = conn.execute(
            """
            UPDATE score_items
            SET status = 'pending', error = NULL, updated_at = ?
            WHERE status = 'scoring'
            """,
            (_now(),),
        )
        return int(cur.rowcount or 0)


def reclaim_stale_scoring(cutoff_iso: str) -> int:
    """worker 挂死但进程还在时：超过评分超时仍停在 scoring 的条目重新入队。"""
    with db_session() as conn:
        cur = conn.execute(
            """
            UPDATE score_items
            SET status = 'pending', error = NULL, updated_at = ?
            WHERE status = 'scoring' AND updated_at < ?
            """,
            (_now(), cutoff_iso),
        )
        return int(cur.rowcount or 0)


def requeue_score_items(status: str) -> int:
    """把失败 / 门控条目重新放回评分队列。"""
    if status not in {"failed", "gated"}:
        return 0
    with db_session() as conn:
        cur = conn.execute(
            """
            UPDATE score_items
            SET status = 'pending', error = NULL, updated_at = ?
            WHERE status = ?
            """,
            (_now(), status),
        )
        return int(cur.rowcount or 0)


def requeue_retryable_failures() -> int:
    """429、超时、网关错误不该永久失败，启动时把它们捞回队列。"""
    with db_session() as conn:
        cur = conn.execute(
            """
            UPDATE score_items
            SET status = 'pending', error = NULL, updated_at = ?
            WHERE status = 'failed' AND (
                error LIKE '%429%'
                OR error LIKE '%评画人数较多%'
                OR error LIKE '%timeout%'
                OR error LIKE '%Timeout%'
                OR error LIKE '%timed out%'
                OR error LIKE '%502%'
                OR error LIKE '%503%'
                OR error LIKE '%504%'
                OR error LIKE '%Connection%'
                OR error LIKE '%排队重试%'
            )
            """,
            (_now(),),
        )
        return int(cur.rowcount or 0)


def count_score_items(status: Optional[str] = None) -> int:
    query = "SELECT COUNT(*) AS n FROM score_items"
    params: List[Any] = []
    if status:
        query += " WHERE status = ?"
        params.append(status)
    with db_session() as conn:
        row = conn.execute(query, params).fetchone()
    return int((row["n"] if row else 0) or 0)


def score_item_exists(original_name: str, batch_date: str) -> bool:
    with db_session() as conn:
        row = conn.execute(
            "SELECT id FROM score_items WHERE original_name = ? AND batch_date = ? LIMIT 1",
            (original_name, batch_date),
        ).fetchone()
    return row is not None


def score_batch_dates() -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT
                batch_date,
                COUNT(*) AS total,
                SUM(CASE WHEN status = 'ready' THEN 1 ELSE 0 END) AS ready,
                SUM(CASE WHEN status IN ('pending', 'scoring') THEN 1 ELSE 0 END) AS running,
                SUM(CASE WHEN status = 'gated' THEN 1 ELSE 0 END) AS gated,
                SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed
            FROM score_items
            GROUP BY batch_date
            ORDER BY batch_date DESC
            """
        ).fetchall()
    return [row_to_dict(row) or {} for row in rows]


def generate_batch_dates() -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT
                COALESCE(batch_date, substr(created_at, 1, 10)) AS batch_date,
                COUNT(*) AS total,
                SUM(CASE WHEN status = 'ready' THEN 1 ELSE 0 END) AS ready,
                SUM(CASE WHEN status IN ('pending', 'generating') THEN 1 ELSE 0 END) AS running,
                SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed
            FROM items
            GROUP BY batch_date
            ORDER BY batch_date DESC
            """
        ).fetchall()
    return [row_to_dict(row) or {} for row in rows]


# ── 人工审判 ────────────────────────────────────────────────


def upsert_score_review(
    *,
    item_id: str,
    user_id: str,
    score_verdict: str,
    score_label_fixed: str,
    score_value_fixed: Optional[float],
    score_reason: str,
    comment_verdict: str,
    comment_fixed: str,
    comment_reason: str,
    ai_score_total: Optional[float],
    ai_score_label: str,
    prediction_id: Optional[str] = None,
    score_band_schema: Optional[str] = None,
) -> Dict[str, Any]:
    stamp = _now()
    with db_session() as conn:
        # 显式绑定的预测快照优先：教师可以针对旧版本 AI 结果合法留档；
        # 版本不符时 for_review 抛 StalePrediction，整个事务回滚，不写审判。
        from app.training import feedback_events, predictions

        prediction = predictions.for_review(conn, item_id, prediction_id)
        if prediction is not None:
            ai_score_total = prediction["score_total"]
            ai_score_label = prediction["score_label"]
            # 分档版本与预测同版绑定：旧 review 快照不被新结果错误套档
            score_band_schema = prediction["label_schema"]
        if not score_band_schema:
            score_band_schema = "legacy_review_bands_v1"
        existing = conn.execute(
            "SELECT id, created_at FROM score_reviews WHERE item_id = ? AND user_id = ?",
            (item_id, user_id),
        ).fetchone()
        payload = (
            score_verdict,
            score_label_fixed,
            score_value_fixed,
            score_reason,
            comment_verdict,
            comment_fixed,
            comment_reason,
            ai_score_total,
            ai_score_label,
            score_band_schema,
            stamp,
        )
        if existing:
            review_id = existing["id"]
            created_at = existing["created_at"]
            conn.execute(
                """
                UPDATE score_reviews SET
                    score_verdict = ?, score_label_fixed = ?, score_value_fixed = ?,
                    score_reason = ?, comment_verdict = ?, comment_fixed = ?,
                    comment_reason = ?, ai_score_total = ?, ai_score_label = ?,
                    ai_score_band_schema = ?, updated_at = ?
                WHERE id = ?
                """,
                payload + (review_id,),
            )
        else:
            review_id = new_id("sr")
            created_at = stamp
            conn.execute(
                """
                INSERT INTO score_reviews (
                    id, item_id, user_id, score_verdict, score_label_fixed,
                    score_value_fixed, score_reason, comment_verdict, comment_fixed,
                    comment_reason, ai_score_total, ai_score_label,
                    ai_score_band_schema, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (review_id, item_id, user_id) + payload[:-1] + (created_at, stamp),
            )
        row = conn.execute("SELECT * FROM score_reviews WHERE id = ?", (review_id,)).fetchone()
        feedback_events.append(conn, row_to_dict(row), prediction)
    return row_to_dict(row) or {}


def score_reviews_by_user(user_id: str) -> Dict[str, Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            "SELECT * FROM score_reviews WHERE user_id = ?", (user_id,)
        ).fetchall()
    result: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        payload = row_to_dict(row)
        if payload:
            result[payload["item_id"]] = payload
    return result


def score_reviews_on_day(user_id: str, day: str) -> List[Dict[str, Any]]:
    """某个专家某一天首次提交的审判（带专家最终分数段字段），用于每日缺档推荐。"""
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT
                score_reviews.id, score_reviews.item_id,
                score_reviews.score_verdict, score_reviews.score_label_fixed,
                score_reviews.score_value_fixed, score_reviews.ai_score_label,
                score_reviews.ai_score_total, score_reviews.ai_score_band_schema
            FROM score_reviews
            WHERE score_reviews.user_id = ?
              AND substr(score_reviews.created_at, 1, 10) = ?
            """,
            (user_id, day),
        ).fetchall()
    return [row_to_dict(row) or {} for row in rows]


def score_reviews_before_day(user_id: str, day: str) -> List[Dict[str, Any]]:
    """某个专家在 day（不含）之前全部审判（带专家最终分数段字段），用于累计缺档推荐。"""
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT
                score_reviews.id, score_reviews.item_id,
                score_reviews.score_verdict, score_reviews.score_label_fixed,
                score_reviews.score_value_fixed, score_reviews.ai_score_label,
                score_reviews.ai_score_total, score_reviews.ai_score_band_schema
            FROM score_reviews
            WHERE score_reviews.user_id = ?
              AND substr(score_reviews.created_at, 1, 10) < ?
            """,
            (user_id, day),
        ).fetchall()
    return [row_to_dict(row) or {} for row in rows]


def latest_review_day_before(user_id: str, before_day: str) -> Optional[str]:
    """该专家在 before_day（不含）之前最近一次有评分的日期；无则返回 None。"""
    with db_session() as conn:
        row = conn.execute(
            """
            SELECT MAX(substr(created_at, 1, 10)) AS d
            FROM score_reviews
            WHERE user_id = ? AND substr(created_at, 1, 10) < ?
            """,
            (user_id, before_day),
        ).fetchone()
    return row["d"] if row and row["d"] else None


def score_reviews_for_item(item_id: str) -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT score_reviews.*, users.username
            FROM score_reviews
            JOIN users ON users.id = score_reviews.user_id
            WHERE item_id = ?
            ORDER BY score_reviews.updated_at DESC
            """,
            (item_id,),
        ).fetchall()
    return [row_to_dict(row) or {} for row in rows]


def all_score_reviews() -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT
                score_reviews.*,
                users.username,
                score_items.batch_date,
                score_items.original_name,
                score_items.art_type_cn
            FROM score_reviews
            JOIN users ON users.id = score_reviews.user_id
            LEFT JOIN score_items ON score_items.id = score_reviews.item_id
            ORDER BY score_reviews.updated_at DESC
            """
        ).fetchall()
    return [row_to_dict(row) or {} for row in rows]


def score_reviews_since(since_iso: str) -> List[Dict[str, Any]]:
    """增量拉取：updated_at ≥ 时间戳的审判（含专家名与条目信息），按时间升序。"""
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT
                score_reviews.*,
                users.username,
                score_items.batch_date,
                score_items.original_name,
                score_items.art_type_cn
            FROM score_reviews
            JOIN users ON users.id = score_reviews.user_id
            LEFT JOIN score_items ON score_items.id = score_reviews.item_id
            WHERE score_reviews.updated_at >= ?
            ORDER BY score_reviews.updated_at ASC
            """,
            (since_iso,),
        ).fetchall()
    return [row_to_dict(row) or {} for row in rows]


def score_reviews_by_user_ready(user_id: str) -> List[Dict[str, Any]]:
    """某个专家在已评分（ready）条目上的审判记录，供个人总结统计。

    只按 user_id 过滤、由 SQL 关联 status，避免每次打开总结都全表捞 score_items。
    """
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT score_reviews.*
            FROM score_reviews
            JOIN score_items ON score_items.id = score_reviews.item_id
            WHERE score_reviews.user_id = ? AND score_items.status = 'ready'
            ORDER BY score_reviews.updated_at DESC
            """,
            (user_id,),
        ).fetchall()
    return [row_to_dict(row) or {} for row in rows]


def score_reviews_of_user(user_id: str, limit: int = 200) -> List[Dict[str, Any]]:
    """某个专家审判过的每一条明细，供后台核对他到底改了什么。"""
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT
                score_reviews.*,
                score_items.batch_date,
                score_items.original_name,
                score_items.art_type_cn,
                score_items.ai_comment
            FROM score_reviews
            LEFT JOIN score_items ON score_items.id = score_reviews.item_id
            WHERE score_reviews.user_id = ?
            ORDER BY score_reviews.updated_at DESC
            LIMIT ?
            """,
            (user_id, max(1, min(500, limit))),
        ).fetchall()
    return [row_to_dict(row) or {} for row in rows]


def evaluations_of_user(user_id: str, limit: int = 200) -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT evaluations.*, items.original_name, items.category, items.kind
            FROM evaluations
            LEFT JOIN items ON items.id = evaluations.item_id
            WHERE evaluations.user_id = ?
            ORDER BY evaluations.updated_at DESC
            LIMIT ?
            """,
            (user_id, max(1, min(500, limit))),
        ).fetchall()
    return [row_to_dict(row) or {} for row in rows]


def all_evaluations() -> List[Dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT evaluations.*, users.username
            FROM evaluations
            JOIN users ON users.id = evaluations.user_id
            ORDER BY evaluations.updated_at DESC
            """
        ).fetchall()
    return [row_to_dict(row) or {} for row in rows]


def _decorate_item(item: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not item:
        return None
    raw = item.get("metadata_json")
    if raw:
        try:
            item["metadata"] = json.loads(raw)
        except json.JSONDecodeError:
            item["metadata"] = {}
    else:
        item["metadata"] = {}
    return item


def _decorate_score_item(item: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not item:
        return None
    raw = item.pop("ai_card_json", None)
    card: Dict[str, Any] = {}
    if raw:
        try:
            parsed = json.loads(raw)
            card = parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            card = {}
    item["ai_card"] = card
    score = card.get("score") if isinstance(card.get("score"), dict) else {}
    dimensions = score.get("dimensions")
    item["ai_dimensions"] = dimensions if isinstance(dimensions, list) else []
    return item


def data_file(relpath: str) -> Path:
    from app.config import DATA_DIR

    path = (DATA_DIR / relpath).resolve()
    if not str(path).startswith(str(DATA_DIR.resolve())):
        raise ValueError("非法路径")
    return path
