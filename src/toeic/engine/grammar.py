"""文法（Part 5 形式）の出題：次の KC と問題の選択、採点、書籍の結果記録。"""

from __future__ import annotations

import random
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from toeic import store
from toeic.config import study_day
from toeic.content.loader import Content
from toeic.engine import mastery
from toeic.engine.apply import apply_attempt
from toeic.engine.common import (
    clamp_ms,
    humanize_interval,
    iso,
    parse_iso,
    pop_pending,
    put_pending,
)

FOCUS_RATIO = 0.7  # 重点 KC の割合（残りは既習 KC との交互練習）
RECENT_DAYS = 3


def grammar_target(settings: dict[str, Any]) -> float:
    return max(0.5, min(float(settings.get("grammar_target", mastery.TARGET_SUCCESS)), 0.9))


def flagged_items(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT DISTINCT item_id FROM item_flags WHERE resolved=0")}


def _last_seen(conn: sqlite3.Connection) -> dict[str, str]:
    return {
        r["item_id"]: r["at"]
        for r in conn.execute(
            "SELECT item_id, MAX(at) AS at FROM attempts WHERE kind IN ('grammar','vocab') AND item_id IS NOT NULL GROUP BY item_id"
        )
    }


def pick_item(
    conn: sqlite3.Connection,
    content: Content,
    kc_id: str,
    theta: float,
    now: datetime,
    rng: random.Random,
    exclude: set[str],
    last_seen: dict[str, str],
    target: float = mastery.TARGET_SUCCESS,
) -> str | None:
    """予測正答率が target（設定の「文法の難しさ」）に近く、最近解いていない問題を選ぶ。"""
    recent_cut = iso(now - timedelta(days=RECENT_DAYS))
    best, best_score = None, float("inf")
    for iid in content.items_by_kc.get(kc_id, []):
        if iid in exclude:
            continue
        item = content.items[iid].item
        b, _ = mastery.get_item_b(conn, iid, item.difficulty_prior)
        score = abs(mastery.sigmoid(theta - b) - target)
        seen = last_seen.get(iid)
        if seen:
            score += 0.25 + (1.0 if seen >= recent_cut else 0.0)
        score += rng.random() * 0.05
        if score < best_score:
            best, best_score = iid, score
    return best


def _weighted(rng: random.Random, pairs: list[tuple[str, float]]) -> str | None:
    pairs = [(k, w) for k, w in pairs if w > 0]
    if not pairs:
        return None
    total = sum(w for _, w in pairs)
    x = rng.random() * total
    for k, w in pairs:
        x -= w
        if x <= 0:
            return k
    return pairs[-1][0]


def next_question(
    conn: sqlite3.Connection,
    content: Content,
    settings: dict[str, Any],
    now: datetime,
    mode: str = "practice",
    rng: random.Random | None = None,
    exclude_item: str | None = None,
) -> dict[str, Any] | None:
    rng = rng or random.Random()
    states = mastery.load_kc_states(conn)
    views = mastery.kc_views(content, states)
    exclude = flagged_items(conn) | ({exclude_item} if exclude_item else set())
    last_seen = _last_seen(conn)

    def theta(kc: str) -> float:
        return states[kc].theta if kc in states else 0.0

    def build(kc: str, qmode: str, card_id: str | None = None) -> dict[str, Any] | None:
        iid = pick_item(conn, content, kc, theta(kc), now, rng, exclude, last_seen, grammar_target(settings))
        if iid is None:
            return None
        return _build(conn, content, iid, qmode, now, card_id)

    if mode == "diagnostic":
        order = {c.id: i for i, c in enumerate(content.categories)}
        cands = sorted(
            (kc for kc in content.kcs.values() if (kc.id not in states or states[kc.id].n == 0) and content.items_by_kc.get(kc.id)),
            key=lambda kc: (order.get(kc.category, 99), -kc.weight),
        )
        for kc in cands:
            q = build(kc.id, "diagnostic")
            if q:
                return q
        return None

    # 1. 習熟済み KC の復習（FSRS の期限が来たもの）
    for r in conn.execute("SELECT card_id, ref FROM cards WHERE kind='kc' AND due<=? ORDER BY due", (iso(now),)):
        if r["ref"] in content.kcs:
            q = build(r["ref"], "kc_review", r["card_id"])
            if q:
                return q

    # 2. 重点 KC（フロンティア）か、交互練習
    frontier = sorted((v for v in views.values() if v.priority > 0), key=lambda v: -v.priority)
    practiced = [v for v in views.values() if v.n > 0 and v.items_total > 0]
    tried: set[str] = set()
    for _ in range(6):
        if frontier and (rng.random() < FOCUS_RATIO or not practiced):
            kc = _weighted(rng, [(v.kc_id, v.priority) for v in frontier[:3] if v.kc_id not in tried])
        else:
            kc = _weighted(rng, [(v.kc_id, (1 - v.p) + 0.1) for v in practiced if v.kc_id not in tried])
        if kc is None:
            break
        tried.add(kc)
        q = build(kc, "practice")
        if q:
            return q
    # 3. どれも出せなければ、問題のある KC から
    for v in sorted(views.values(), key=lambda v: -v.priority):
        if v.items_total:
            q = build(v.kc_id, "practice")
            if q:
                return q
    return None


def _build(conn: sqlite3.Connection, content: Content, item_id: str, mode: str, now: datetime, card_id: str | None) -> dict[str, Any]:
    item = content.items[item_id].item
    token = put_pending(
        conn, {"type": "mcq", "item_id": item_id, "mode": mode, "card_id": card_id, "answer": item.answer}, now
    )
    return {
        "kind": "grammar",
        "type": "mcq",
        "token": token,
        "mode": mode,
        "prompt": item.stem,
        "choices": item.choices,
        "item_id": item_id,
        "stem_style": True,
    }


def answer(
    conn: sqlite3.Connection,
    content: Content,
    settings: dict[str, Any],
    token: str,
    now: datetime,
    choice: int | None,
    response_ms: Any = None,
) -> dict[str, Any]:
    p = pop_pending(conn, token)
    if p is None:
        raise LookupError("この問題はすでに回答済みか、期限切れです")
    rec = content.items.get(p["item_id"])
    if rec is None:
        raise LookupError("この問題は教材から削除されました")
    item = rec.item
    ms = clamp_ms(response_ms)
    if ms is None:
        ms = clamp_ms((now - parse_iso(p["_shown_at"])).total_seconds() * 1000)
    idx = int(choice) if choice is not None and 0 <= int(choice) < 4 else None
    correct = idx == item.answer
    row = {
        "at": iso(now),
        "study_day": study_day(now),
        "kind": "grammar",
        "mode": p["mode"],
        "card_id": p.get("card_id"),
        "item_id": item.id,
        "facet": None,
        "chosen": item.choices[idx] if idx is not None else None,
        "correct": int(correct),
        "response_ms": ms,
        "hinted": 0,
        "payload": {"chosen_index": idx},
    }
    store.insert_attempt(conn, row)
    result = apply_attempt(conn, content, settings, row)
    conn.commit()
    kcs = []
    for k in item.kcs:
        kc = content.kcs.get(k)
        if kc is None:
            continue
        before, after = result.get("changes", {}).get(k, (None, None))
        kcs.append({"id": k, "name": kc.name, "summary": kc.summary, "p_before": before, "p_after": after})
    fb: dict[str, Any] = {
        "correct": correct,
        "answer": item.answer,
        "chosen": idx,
        "explanation": item.explanation_ja,
        "translation": item.translation_ja,
        "kcs": kcs,
        "item_id": item.id,
        "seconds": round(ms / 1000, 1) if ms is not None else None,
    }
    if idx is not None and not correct:
        mk = item.distractor_kcs.get(str(idx))
        if mk and mk in content.kcs:
            fb["misconception"] = content.kcs[mk].name
    if result.get("mastered"):
        fb["mastered"] = [content.kcs[k].name for k in result["mastered"]]
    if "due" in result:
        fb["next_review"] = humanize_interval(parse_iso(result["due"]) - now)
    return fb


def flag_item(conn: sqlite3.Connection, item_id: str, note: str | None, now: datetime) -> None:
    conn.execute("INSERT INTO item_flags(item_id, at, note) VALUES(?, ?, ?)", (item_id, iso(now), note))
    conn.commit()
