"""1 件の解答（attempt）を学習状態に反映する。

ライブの解答処理と `toeic rebuild`（ログからの再計算）の両方がこの関数を通るので、
アルゴリズムを変えても過去のログから状態を作り直せる。
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from fsrs import Rating

from toeic.content.loader import Content
from toeic.engine import formats, mastery, srs
from toeic.engine.common import iso, parse_iso


def apply_attempt(conn: sqlite3.Connection, content: Content, settings: dict[str, Any], row: Any) -> dict[str, Any]:
    at = parse_iso(row["at"])
    payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
    sched = srs.make_scheduler(settings["desired_retention"])
    result: dict[str, Any] = {}
    kind, mode = row["kind"], row["mode"]

    if kind == "vocab":
        card_id, facet = row["card_id"], row["facet"]
        sense_id = card_id.split("|")[0]
        if mode == "intro":
            srs.create_card(conn, card_id, "vocab", sense_id, facet, at, due=at + srs.INTRO_DELAY)
            return result
        if srs.get_card(conn, card_id) is None:
            srs.create_card(conn, card_id, "vocab", sense_id, facet, at)
        if mode == "intro_known":
            rating = Rating.Easy
        else:
            fmt = formats.format_of(payload, facet)
            letters = formats.letters(row["chosen"])  # 正解なら入力した文字 = 答え
            rating = srs.rating_for(fmt, bool(row["correct"]), row["response_ms"], bool(row["hinted"]), letters)
        if facet in srs.SKIP_STEPS_FACETS and rating != Rating.Again:
            card = srs.review(conn, srs.make_scheduler(settings["desired_retention"], learning_steps=False), card_id, rating, at)
        else:
            card = srs.review(conn, sched, card_id, rating, at)
        result["rating"] = int(rating)
        result["due"] = iso(card.due)
        enabled = formats.enabled_formats(settings)
        has_use = formats.use_available(content, sense_id, enabled)
        has_recall = "recall" in formats.active_facets(enabled)
        unlocked = srs.maybe_unlock(conn, sense_id, facet, card, has_use, at) if facet != "recognize" or has_recall else None
        if unlocked:
            result["unlocked"] = unlocked
        item_id = row["item_id"]
        if item_id and not item_id.startswith("tpl:"):
            b, _ = mastery.get_item_b(conn, item_id)
            mastery.save_item_state(conn, item_id, b, bool(row["correct"]), row["response_ms"], row["at"])
        return result

    if kind == "grammar":
        item_id = row["item_id"]
        rec = content.items.get(item_id)
        if rec is None:
            return result  # 問題が削除された：ログは残すが状態には反映しない
        kcs = [k for k in rec.item.kcs if k in content.kcs]
        prior = rec.item.difficulty_prior
        misconception = None
        chosen_idx = payload.get("chosen_index")
        if not row["correct"] and chosen_idx is not None:
            misconception = rec.item.distractor_kcs.get(str(chosen_idx))
        if not kcs:
            return result
        boost = 1.5 if mode == "diagnostic" else 1.0
        changes = mastery.update_elo(
            conn, kcs, item_id, prior, bool(row["correct"]), row["response_ms"], row["at"], misconception, boost
        )
        result["changes"] = changes
        _mastery_and_review(conn, kcs, row, sched, result)
        return result

    if kind == "listening":
        from toeic.engine.listening import outcome
        from toeic.models import split_question_id

        parsed = split_question_id(row["item_id"])
        rec = content.lsets.get(parsed[0]) if parsed else None
        if parsed is None or rec is None or parsed[1] >= len(rec.set.questions):
            return result  # 問題が削除された：ログは残すが状態には反映しない
        q = rec.set.questions[parsed[1]]
        if q.skill not in content.lkcs or row["hinted"]:
            return result  # スクリプトを見てから答えたものは、聞き取りの実力の推定に使わない
        y = outcome(bool(row["correct"]), int(payload.get("plays") or 1), float(payload.get("rate") or 1.0))
        result["changes"] = mastery.update_elo(
            conn, [q.skill], row["item_id"], q.difficulty_prior, bool(row["correct"]), row["response_ms"], row["at"], y=y
        )
        _mastery_and_review(conn, [q.skill], row, sched, result)
        return result

    return result


def _mastery_and_review(conn: sqlite3.Connection, kcs: list[str], row: Any, sched: Any, result: dict[str, Any]) -> None:
    """習熟の判定と、習熟した KC の復習カード（文法・リスニング共通）。"""
    at = parse_iso(row["at"])
    for kc in kcs:
        s = mastery.get_kc_state(conn, kc)
        cid = srs.kc_card_id(kc)
        if s.mastered_at is None and mastery.is_mastered(s):
            s.mastered_at = row["at"]
            mastery.save_kc_state(conn, s)
            if srs.get_card(conn, cid) is None:
                srs.create_card(conn, cid, "kc", kc, None, at)
                srs.review(conn, sched, cid, Rating.Good, at)
            result.setdefault("mastered", []).append(kc)
        elif s.mastered_at is not None and s.p < mastery.UNMASTER_P:
            s.mastered_at = None
            mastery.save_kc_state(conn, s)
            result.setdefault("unmastered", []).append(kc)
    if row["mode"] == "kc_review" and row["card_id"] and srs.get_card(conn, row["card_id"]) is not None:
        rating = srs.rating_for("kc", bool(row["correct"]), row["response_ms"], bool(row["hinted"]))
        card = srs.review(conn, sched, row["card_id"], rating, at)
        result["due"] = iso(card.due)


def rebuild(conn: sqlite3.Connection, content: Content, settings: dict[str, Any]) -> int:
    from toeic import store

    store.clear_derived(conn)
    n = 0
    for row in conn.execute("SELECT * FROM attempts ORDER BY id").fetchall():
        apply_attempt(conn, content, settings, row)
        n += 1
    store.set_meta(conn, "derived_version", str(store.DERIVED_VERSION))
    conn.commit()
    return n


def ensure_current(conn: sqlite3.Connection, content: Content, settings: dict[str, Any]) -> int | None:
    """派生データが古い作り方のままなら、解答ログから作り直す。作り直した件数を返す。"""
    from toeic import store

    if store.get_meta(conn, "derived_version") == str(store.DERIVED_VERSION):
        return None
    return rebuild(conn, content, settings)
