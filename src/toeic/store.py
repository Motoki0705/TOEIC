"""SQLite：解答ログ（追記専用）と、そこから計算する学習状態。

attempts 以外のテーブルはすべて派生データで、`toeic rebuild` で attempts から作り直せる。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from toeic import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS attempts (
    id          INTEGER PRIMARY KEY,
    at          TEXT NOT NULL,          -- UTC ISO 8601
    study_day   TEXT NOT NULL,          -- ローカルの学習日 YYYY-MM-DD
    kind        TEXT NOT NULL,          -- vocab | grammar
    mode        TEXT NOT NULL,          -- new（新しい語の最初の 1 問）| intro | intro_known（以前の「覚える」「もう知っている」）| learn | review | practice | diagnostic | kc_review
    card_id     TEXT,                   -- 語彙カード / KC 復習カード
    item_id     TEXT,                   -- 問題 id（テンプレート問題は tpl:...）
    facet       TEXT,                   -- recognize | recall | use（出題形式は payload.format）
    chosen      TEXT,                   -- 選んだ選択肢・入力（NULL = わからない）
    correct     INTEGER NOT NULL,
    response_ms INTEGER,
    hinted      INTEGER NOT NULL DEFAULT 0,
    payload     TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS attempts_day ON attempts(study_day);
CREATE INDEX IF NOT EXISTS attempts_item ON attempts(item_id);
CREATE INDEX IF NOT EXISTS attempts_card ON attempts(card_id);

-- ---- 以下は派生データ ----
CREATE TABLE IF NOT EXISTS cards (
    card_id     TEXT PRIMARY KEY,       -- 語彙: <sense_id>|recognize   KC: kc|<kc_id>
    kind        TEXT NOT NULL,          -- vocab | kc
    ref         TEXT NOT NULL,          -- sense_id または kc_id
    facet       TEXT,
    fsrs        TEXT NOT NULL,          -- fsrs.Card の JSON
    due         TEXT NOT NULL,
    stability   REAL,
    state       INTEGER NOT NULL,
    reps        INTEGER NOT NULL DEFAULT 0,
    lapses      INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    created_day TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS cards_due ON cards(kind, due);
CREATE INDEX IF NOT EXISTS cards_ref ON cards(ref);

CREATE TABLE IF NOT EXISTS kc_state (
    kc_id       TEXT PRIMARY KEY,
    theta       REAL NOT NULL DEFAULT 0,
    n           INTEGER NOT NULL DEFAULT 0,
    recent      TEXT NOT NULL DEFAULT '[]',   -- 直近の正誤（1/0）
    last_at     TEXT,
    mastered_at TEXT
);

CREATE TABLE IF NOT EXISTS item_state (
    item_id     TEXT PRIMARY KEY,
    b           REAL NOT NULL DEFAULT 0,
    n           INTEGER NOT NULL DEFAULT 0,
    n_correct   INTEGER NOT NULL DEFAULT 0,
    total_ms    INTEGER NOT NULL DEFAULT 0,
    last_at     TEXT
);

-- 推移のグラフ用：カードの復習ごとの状態と、KC の θ の変化
CREATE TABLE IF NOT EXISTS card_log (
    id          INTEGER PRIMARY KEY,
    card_id     TEXT NOT NULL,
    at          TEXT NOT NULL,
    study_day   TEXT NOT NULL,
    rating      INTEGER NOT NULL,
    state       INTEGER NOT NULL,
    stability   REAL,
    due         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS card_log_card ON card_log(card_id);
CREATE TABLE IF NOT EXISTS kc_log (
    id          INTEGER PRIMARY KEY,
    kc_id       TEXT NOT NULL,
    at          TEXT NOT NULL,
    study_day   TEXT NOT NULL,
    theta       REAL NOT NULL
);

-- ---- 派生データではないもの ----
CREATE TABLE IF NOT EXISTS pending (
    token       TEXT PRIMARY KEY,
    created_at  TEXT NOT NULL,
    payload     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS item_flags (
    id          INTEGER PRIMARY KEY,
    item_id     TEXT NOT NULL,
    at          TEXT NOT NULL,
    note        TEXT,
    resolved    INTEGER NOT NULL DEFAULT 0
);
-- 聞いた記録（長文・言い回し。採点しないので学習状態には使わない）
CREATE TABLE IF NOT EXISTS plays (
    id          INTEGER PRIMARY KEY,
    at          TEXT NOT NULL,
    study_day   TEXT NOT NULL,
    ref         TEXT NOT NULL           -- 長文・言い回し・自分の英文（my-<id>）の id
);
CREATE INDEX IF NOT EXISTS plays_ref ON plays(ref);
-- 自分で貼り付けた英文（ブラウザの音声で聞く）
CREATE TABLE IF NOT EXISTS my_texts (
    id          INTEGER PRIMARY KEY,
    at          TEXT NOT NULL,
    title       TEXT NOT NULL,
    body        TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL
);
"""

DERIVED_TABLES = ["cards", "kc_state", "item_state", "card_log", "kc_log"]
# 派生データの作り方（テーブル・アルゴリズム）を変えたら上げる。起動時に自動で作り直す。
DERIVED_VERSION = 4

# 1 日の上限は設けない（新出語・復習とも、続けたいだけ続けられる）
DEFAULT_SETTINGS: dict[str, Any] = {
    "desired_retention": 0.9,
    # 新出語を出すデッキ（優先順）。book:* は書籍すべて。
    "vocab_decks": ["book:*", "custom", "tsl"],
    # 単語の出題形式（engine/formats.py の id）。形式を 1 つも選んでいない段階は出題しない
    "vocab_formats": [
        "meaning", "judge", "listen", "context",
        "pick_en", "scramble", "spell", "dictation",
        "cloze", "cloze_type", "family", "item",
    ],
    "vocab_new_every": 2,  # 復習がたまっているとき、復習この数ごとに新しい語を 1 つ混ぜる
    "vocab_auto_next": True,  # 正解したら自動で次の問題へ進む
    "session_size": 20,
    "grammar_session_size": 10,
    # 文法の問題を選ぶときに狙う正答率（高いほど易しい問題を出す）
    "grammar_target": 0.72,
    # リスニング
    "listening_session_size": 10,  # 1 セッションの音声の数
    "listening_target": 0.72,  # 問題を選ぶときに狙う正答率
    "listening_speed": 1.0,  # 再生の速さ
    "listening_replay": "free",  # free: 何度でも聞き直せる / once: 本番と同じ 1 回だけ
    "listening_accents": ["us", "uk", "ca", "au"],  # 出題する話し手の訛り
    "listening_types": ["lc_short", "lc_dictation", "part2", "part3", "part4"],  # 出題する種類
}


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = path or config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(SCHEMA)
    return conn


def get_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    out = dict(DEFAULT_SETTINGS)
    for row in conn.execute("SELECT key, value FROM settings"):
        if row["key"] in DEFAULT_SETTINGS:  # 廃止した設定（1 日の上限など）は無視する
            out[row["key"]] = json.loads(row["value"])
    return out


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value)
    )


def save_settings(conn: sqlite3.Connection, values: dict[str, Any]) -> None:
    for k, v in values.items():
        if k not in DEFAULT_SETTINGS:
            raise KeyError(k)
        conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (k, json.dumps(v, ensure_ascii=False)),
        )
    conn.commit()


def insert_attempt(conn: sqlite3.Connection, row: dict[str, Any]) -> int:
    row = dict(row)
    row["payload"] = json.dumps(row.get("payload", {}), ensure_ascii=False)
    cols = ", ".join(row)
    qs = ", ".join("?" for _ in row)
    cur = conn.execute(f"INSERT INTO attempts({cols}) VALUES({qs})", list(row.values()))
    return int(cur.lastrowid)


def clear_derived(conn: sqlite3.Connection) -> None:
    for t in DERIVED_TABLES:
        conn.execute(f"DELETE FROM {t}")
