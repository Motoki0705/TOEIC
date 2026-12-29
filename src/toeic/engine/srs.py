"""FSRS による間隔反復（語彙カードと、習熟した文法 KC の復習カード）。"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from fsrs import Card, Rating, Scheduler, State

from toeic.config import study_day, study_day_start
from toeic.engine.common import iso
from toeic.engine.formats import FORMATS

FACETS = ("recognize", "recall", "use")
FACET_JA = {"recognize": "意味", "recall": "英語", "use": "用法"}
FACET_DESC = {
    "recognize": "英語を見て（聞いて）意味がわかる",
    "recall": "意味から英語が出てくる・書ける",
    "use": "文の中で正しく使える",
}

# 段階ごとの (速いとみなす上限, 遅いとみなす下限) ミリ秒。出題形式ごとの基準は formats.FORMATS
THRESHOLDS_MS = {
    "recognize": (2500, 8000),
    "recall": (4000, 15000),
    "use": (6000, 25000),
    "kc": (15000, 40000),
}

# 安定度（日）による段階。stage_of で使う
STAGES = [
    ("learning", "学習中", "覚えたて。数分〜数日の間隔で復習します"),
    ("short", "短期", "記憶の持ちが 1 週間未満"),
    ("mid", "中期", "記憶の持ちが 1〜3 週間"),
    ("mature", "定着", "記憶の持ちが 3 週間以上"),
]
STAGE_JA = {k: name for k, name, _ in STAGES}
MATURE_DAYS = 21.0


def stage_of(state: int | None, stability: float | None) -> str:
    if state != int(State.Review) or stability is None:
        return "learning"
    if stability < 7:
        return "short"
    if stability < MATURE_DAYS:
        return "mid"
    return "mature"

# カードは 1 語義に 1 枚。記憶の持ち（安定度・日）がこれを超えたら、上の段階の形式も混ぜる。
OPEN_RECALL_STABILITY = 4.0
OPEN_USE_STABILITY = 10.0
INTRO_DELAY = timedelta(seconds=60)


def make_scheduler(desired_retention: float, learning_steps: bool = True) -> Scheduler:
    # ファジング（間隔の揺らぎ）は切る：attempts から作り直したときに同じ結果になるように
    if learning_steps:
        return Scheduler(desired_retention=desired_retention, enable_fuzzing=False)
    return Scheduler(desired_retention=desired_retention, enable_fuzzing=False, learning_steps=())


def rating_for(kind: str, correct: bool, response_ms: int | None, hinted: bool, letters: int | None = None) -> Rating:
    """kind は出題形式（formats.FORMATS のキー）か、段階・"kc"。letters は答えの文字数（入力する形式で使う）。"""
    if not correct:
        return Rating.Again
    fmt = FORMATS.get(kind)
    fast, slow = fmt.thresholds(letters) if fmt else THRESHOLDS_MS[kind]
    if hinted or (response_ms is not None and response_ms > slow):
        return Rating.Hard
    rating = Rating.Easy if response_ms is not None and response_ms < fast else Rating.Good
    if fmt and rating > fmt.max_rating:
        rating = fmt.max_rating
    return rating


def vocab_card_id(sense_id: str) -> str:
    """単語のカード（1 語義に 1 枚）。以前は段階ごとに 1 枚で、末尾が段階の名前だった（ログにはその id も残っている）。"""
    return f"{sense_id}|recognize"


def open_facets(state: int | None, stability: float | None) -> list[str]:
    """記憶の持ちに応じて出してよい段階。覚えたて・忘れた直後は「意味」だけ。"""
    out = ["recognize"]
    if state in (int(State.Review), int(State.Relearning)) and stability is not None:
        out += ["recall"] if stability >= OPEN_RECALL_STABILITY else []
        out += ["use"] if stability >= OPEN_USE_STABILITY else []
    return out


def kc_card_id(kc_id: str) -> str:
    return f"kc|{kc_id}"


def get_card(conn: sqlite3.Connection, card_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM cards WHERE card_id=?", (card_id,)).fetchone()


def create_card(
    conn: sqlite3.Connection,
    card_id: str,
    kind: str,
    ref: str,
    facet: str | None,
    now: datetime,
    due: datetime | None = None,
) -> None:
    due = due or now
    card = Card(card_id=1, due=due)
    conn.execute(
        """INSERT OR IGNORE INTO cards(card_id, kind, ref, facet, fsrs, due, stability, state, created_at, created_day)
           VALUES(?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)""",
        (card_id, kind, ref, facet, card.to_json(), iso(due), int(card.state), iso(now), study_day(now)),
    )


def review(conn: sqlite3.Connection, sched: Scheduler, card_id: str, rating: Rating, now: datetime) -> Card:
    row = get_card(conn, card_id)
    if row is None:
        raise KeyError(card_id)
    card = Card.from_json(row["fsrs"])
    was_review = card.state == State.Review
    card, _ = sched.review_card(card, rating, review_datetime=now)
    conn.execute(
        """UPDATE cards SET fsrs=?, due=?, stability=?, state=?, reps=reps+1, lapses=lapses+?
           WHERE card_id=?""",
        (
            card.to_json(),
            iso(card.due),
            card.stability,
            int(card.state),
            1 if (was_review and rating == Rating.Again) else 0,
            card_id,
        ),
    )
    conn.execute(
        "INSERT INTO card_log(card_id, at, study_day, rating, state, stability, due) VALUES(?, ?, ?, ?, ?, ?, ?)",
        (card_id, iso(now), study_day(now), int(rating), int(card.state), card.stability, iso(card.due)),
    )
    return card


def retrievability(sched: Scheduler, fsrs_json: str, now: datetime) -> float | None:
    """今テストしたら思い出せる確率の推定（FSRS）。まだ復習していないカードは None。"""
    card = Card.from_json(fsrs_json)
    if card.last_review is None:
        return None
    return float(sched.get_card_retrievability(card, current_datetime=now))


def first_answer(
    conn: sqlite3.Connection, card_id: str, sense_id: str, rating: Rating, now: datetime, desired_retention: float
) -> None:
    """新しい語の最初の 1 問（意味を見せずに出す）を反映する。

    正解した語は知っていたとみなして長い間隔から始めるが、勘で当たることもあるので翌学習日に 1 回だけ確かめる。
    不正解の語は、答え合わせで意味を見たところ。覚えたかを 1 分後に確かめる。
    """
    if rating == Rating.Again:
        create_card(conn, card_id, "vocab", sense_id, "recognize", now, due=now + INTRO_DELAY)
        return
    create_card(conn, card_id, "vocab", sense_id, "recognize", now)
    sched = make_scheduler(desired_retention, learning_steps=False)
    card = review(conn, sched, card_id, Rating.Good if rating == Rating.Hard else Rating.Easy, now)
    tomorrow = study_day_start(now) + timedelta(days=1)
    if card.due > tomorrow:
        card.due = tomorrow
        conn.execute("UPDATE cards SET fsrs=?, due=? WHERE card_id=?", (card.to_json(), iso(tomorrow), card_id))
