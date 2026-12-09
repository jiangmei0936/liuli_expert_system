"""Training metadata shares the platform transaction boundary, never its credentials."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app import db

_initialized: set[str] = set()


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def identifier(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def init_schema() -> None:
    key = str(db.DB_PATH.resolve())
    if key in _initialized:
        return
    with db.db_session() as connection:
        for schema in sorted(Path(__file__).parent.glob("schema*.sql")):
            connection.executescript(schema.read_text())
    _initialized.add(key)


def audit(connection, action: str, subject: str, actor: str, payload: dict) -> None:
    connection.execute(
        "INSERT INTO training_audit "
        "(id, action, subject_id, actor_id, payload_json, created_at) VALUES (?,?,?,?,?,?)",
        (identifier("audit"), action, subject, actor, encode(payload), timestamp()),
    )
