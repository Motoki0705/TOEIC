"""エンジン共通の小物（時刻の文字列化、出題中の問題の保持）。"""

from __future__ import annotations

import json
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any


def iso(dt: datetime) -> str:
    """比較可能な UTC 文字列（秒精度・固定形式）。DB の due 比較は文字列比較で行う。"""
    return dt.astimezone(UTC).replace(microsecond=0).isoformat()


def parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(s).astimezone(UTC)


MAX_RESPONSE_MS = 5 * 60 * 1000


def clamp_ms(ms: Any) -> int | None:
    try:
        v = int(ms)
    except (TypeError, ValueError):
        return None
    return max(0, min(v, MAX_RESPONSE_MS))


def put_pending(conn: sqlite3.Connection, payload: dict[str, Any], now: datetime) -> str:
    """出題した問題（正解を含む）をサーバ側に保持し、ブラウザには token だけ渡す。"""
    conn.execute("DELETE FROM pending WHERE created_at < ?", (iso(now - timedelta(days=1)),))
    token = secrets.token_urlsafe(12)
    conn.execute(
        "INSERT INTO pending(token, created_at, payload) VALUES(?, ?, ?)",
        (token, iso(now), json.dumps(payload, ensure_ascii=False)),
    )
    conn.commit()
    return token


def pop_pending(conn: sqlite3.Connection, token: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT payload, created_at FROM pending WHERE token=?", (token,)).fetchone()
    if row is None:
        return None
    conn.execute("DELETE FROM pending WHERE token=?", (token,))
    payload = json.loads(row["payload"])
    payload["_shown_at"] = row["created_at"]
    return payload


def humanize_interval(delta: timedelta) -> str:
    secs = delta.total_seconds()
    if secs < 3600:
        return f"{max(1, round(secs / 60))}分後"
    if secs < 86400:
        return f"{round(secs / 3600)}時間後"
    days = secs / 86400
    if days < 31:
        return f"{round(days)}日後"
    if days < 365:
        return f"{round(days / 30)}か月後"
    return f"{days / 365:.1f}年後"
