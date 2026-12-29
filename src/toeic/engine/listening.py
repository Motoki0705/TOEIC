"""リスニングの出題：次の音声（問題）の選択、採点。

文法と同じく、技能（content/listening/skills.yaml の KC）ごとに実力 θ（Elo）を推定し、
前提がそろった・まだ身についていない技能を重点に、予測正答率が設定の値に近い問題を選ぶ。
1 つの音声に設問が 1〜3 問あり、設問ごとに解答ログ（attempts）を 1 行ずつ残す（item_id は "l-xxxx#n"）。
"""

from __future__ import annotations

import json
import random
import re
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from toeic import audio, store
from toeic.config import study_day
from toeic.content.loader import Content
from toeic.engine import mastery
from toeic.engine.apply import apply_attempt
from toeic.engine.common import clamp_ms, iso, parse_iso, pop_pending, put_pending
from toeic.models import ACCENT_JA, LISTENING_TYPE_JA, split_question_id

FOCUS_RATIO = 0.7  # 重点の技能の割合（残りは練習済みの技能）
RECENT_DAYS = 7  # この日数のうちに聞いた音声は、ほかに無いときだけ出す
SPEEDS = (0.8, 0.9, 1.0, 1.1, 1.2)

INSTRUCTIONS = {
    "lc_short": "英文を聞いて、意味に合うものを選んでください。",
    "lc_dictation": "英文を聞いて、空欄に入る語句を書き取ってください。",
    "part2": "質問や発言に続いて、3 つの応答 (A)(B)(C) が流れます。最も適切な応答を選んでください。",
    "part3": "会話を聞いて、設問に答えてください。設問は先に読んでおけます。",
    "part4": "説明文を聞いて、設問に答えてください。設問は先に読んでおけます。",
}


def listening_target(settings: dict[str, Any]) -> float:
    return max(0.5, min(float(settings.get("listening_target", mastery.TARGET_SUCCESS)), 0.9))


def listening_speed(settings: dict[str, Any]) -> float:
    v = float(settings.get("listening_speed", 1.0))
    return min(SPEEDS, key=lambda s: abs(s - v))


def outcome(correct: bool, plays: int, rate: float) -> float:
    """Elo の観測値。聞き直した・遅く再生したときの正解は、1 回で聞き取れた正解より低く数える。"""
    if not correct:
        return 0.0
    y = 1.0 if plays <= 1 else 0.85 if plays == 2 else 0.7
    if rate < 0.95:
        y *= 0.85
    return y


# --------------------------------------------------------------------------- 出せる問題


def available_keys() -> set[str]:
    d = audio.audio_dir()
    if not d.is_dir():
        return set()
    return {p.name.removesuffix(audio.AUDIO_EXT) for p in d.iterdir() if p.name.endswith(audio.AUDIO_EXT)}


def enabled_types(settings: dict[str, Any]) -> set[str]:
    """設定で選んだ種類（短い文・書き取り・Part 2〜4）。"""
    return set(settings.get("listening_types") or LISTENING_TYPE_JA) & set(LISTENING_TYPE_JA) or set(LISTENING_TYPE_JA)


def flagged_sets(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT DISTINCT item_id FROM item_flags WHERE resolved=0 AND item_id LIKE 'l-%'")}


def playable_sets(conn: sqlite3.Connection, content: Content, settings: dict[str, Any], have: set[str] | None = None) -> set[str]:
    """音声がそろっていて、設定の種類・訛りに合い、報告されていない（出題できる）問題。"""
    have = available_keys() if have is None else have
    accents = set(settings.get("listening_accents") or ACCENT_JA)
    types = enabled_types(settings)
    flagged = flagged_sets(conn)
    out = set()
    for sid, rec in content.lsets.items():
        ls = rec.set
        if ls.status != "approved" or ls.type not in types or sid in flagged:
            continue
        if any(sp.accent not in accents for sp in ls.speakers.values()):
            continue
        clips = content.lclips.get(sid)
        if clips and all(c.key in have for c in clips):
            out.add(sid)
    return out


def questions_by_skill(content: Content, sets: set[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for skill, qids in content.lquestions_by_skill.items():
        out[skill] = [q for q in qids if q.split("#")[0] in sets]
    return out


def _last_heard(conn: sqlite3.Connection) -> dict[str, str]:
    out: dict[str, str] = {}
    for r in conn.execute("SELECT item_id, MAX(at) AS at FROM attempts WHERE kind='listening' GROUP BY item_id"):
        sid = r["item_id"].split("#")[0]
        if r["at"] > out.get(sid, ""):
            out[sid] = r["at"]
    return out


def pick_set(
    conn: sqlite3.Connection,
    content: Content,
    qids: list[str],
    theta: float,
    now: datetime,
    rng: random.Random,
    exclude: set[str],
    last_heard: dict[str, str],
    target: float,
) -> str | None:
    """その技能の設問のうち、予測正答率が target に近く、最近聞いていない音声を選ぶ。"""
    recent_cut = iso(now - timedelta(days=RECENT_DAYS))
    best, best_score = None, float("inf")
    for qid in qids:
        parsed = split_question_id(qid)
        if parsed is None or parsed[0] in exclude:
            continue
        sid, idx = parsed
        q = content.lsets[sid].set.questions[idx]
        b, _ = mastery.get_item_b(conn, qid, q.difficulty_prior)
        score = abs(mastery.sigmoid(theta - b) - target)
        seen = last_heard.get(sid)
        if seen:
            score += 0.25 + (1.0 if seen >= recent_cut else 0.0)
        score += rng.random() * 0.05
        if score < best_score:
            best, best_score = sid, score
    return best


def _weighted(rng: random.Random, pairs: list[tuple[str, float]]) -> str | None:
    pairs = [(k, w) for k, w in pairs if w > 0]
    if not pairs:
        return None
    x = rng.random() * sum(w for _, w in pairs)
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
    rng: random.Random | None = None,
    exclude_set: str | None = None,
) -> dict[str, Any]:
    """次の音声。出せるものが無ければ {"done": True, "reason": ...}。"""
    rng = rng or random.Random()
    sets = playable_sets(conn, content, settings)
    if not sets:
        approved = [s for s, r in content.lsets.items() if r.set.status == "approved"]
        return {"done": True, "reason": "no_audio" if approved else "no_items"}
    by_skill = questions_by_skill(content, sets)
    states = mastery.load_kc_states(conn)
    views = mastery.kc_views(content, states, content.lkcs, by_skill)
    exclude = {exclude_set} if exclude_set else set()
    last_heard = _last_heard(conn)
    target = listening_target(settings)

    def theta(skill: str) -> float:
        return states[skill].theta if skill in states else 0.0

    def build(skill: str, qmode: str, card_id: str | None = None) -> dict[str, Any] | None:
        sid = pick_set(conn, content, by_skill.get(skill, []), theta(skill), now, rng, exclude, last_heard, target)
        if sid is None:
            return None
        return _build(conn, content, settings, sid, qmode, now, skill, card_id)

    # 1. 身についた技能の復習（期限が来たもの）
    for r in conn.execute("SELECT card_id, ref FROM cards WHERE kind='kc' AND due<=? ORDER BY due", (iso(now),)):
        if r["ref"] in content.lkcs:
            q = build(r["ref"], "kc_review", r["card_id"])
            if q:
                return q
    # 2. 重点の技能か、練習済みの技能
    frontier = sorted((v for v in views.values() if v.priority > 0), key=lambda v: -v.priority)
    practiced = [v for v in views.values() if v.n > 0 and v.items_total > 0]
    tried: set[str] = set()
    for _ in range(6):
        if frontier and (rng.random() < FOCUS_RATIO or not practiced):
            skill = _weighted(rng, [(v.kc_id, v.priority) for v in frontier[:3] if v.kc_id not in tried])
        else:
            skill = _weighted(rng, [(v.kc_id, (1 - v.p) + 0.1) for v in practiced if v.kc_id not in tried])
        if skill is None:
            break
        tried.add(skill)
        q = build(skill, "practice")
        if q:
            return q
    # 3. どれも出せなければ、問題のある技能から
    for v in sorted(views.values(), key=lambda v: -v.priority):
        if v.items_total:
            q = build(v.kc_id, "practice")
            if q:
                return q
    return {"done": True, "reason": "no_items"}


def _build(
    conn: sqlite3.Connection,
    content: Content,
    settings: dict[str, Any],
    sid: str,
    mode: str,
    now: datetime,
    focus: str,
    card_id: str | None,
) -> dict[str, Any]:
    ls = content.lsets[sid].set
    token = put_pending(
        conn,
        {"type": "listening", "set_id": sid, "mode": mode, "card_id": card_id, "focus": focus, "hinted": False},
        now,
    )
    questions = []
    for i, q in enumerate(ls.questions):
        if ls.type == "lc_dictation":
            questions.append({"index": i, "answer_mode": "typed", "blank": q.blank})
        elif ls.type == "part2":
            # 本番と同じく、応答は音声だけで、文字は答えたあとに見せる
            questions.append({"index": i, "answer_mode": "choice", "labels": ["A", "B", "C"]})
        else:
            questions.append({"index": i, "answer_mode": "choice", "question": q.question, "choices": q.choices})
    clips = [
        {"url": f"/audio/{c.key}{audio.AUDIO_EXT}", "kind": c.kind, "index": c.index, "speaker": c.speaker}
        for c in content.lclips[sid]
    ]
    return {
        "kind": "listening",
        "token": token,
        "mode": mode,
        "set_id": sid,
        "type": ls.type,
        "type_ja": LISTENING_TYPE_JA[ls.type],
        "instructions": INSTRUCTIONS[ls.type],
        "clips": clips,
        "questions": questions,
        "speed": listening_speed(settings),
        "replay": settings.get("listening_replay", "free"),
    }


# --------------------------------------------------------------------------- 採点


def _norm_answer(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower().replace("’", "'"))


def _osa(a: str, b: str) -> int:
    """編集距離（隣り合う 2 文字の入れ替えも 1 回と数える）。"""
    d = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a) + 1):
        d[i][0] = i
    for j in range(len(b) + 1):
        d[0][j] = j
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[-1][-1]


def judge_typed(text: str | None, answer_text: str, accept: list[str]) -> tuple[bool, bool]:
    """書き取りの採点。(正解か, つづりの小さな誤りを許して正解にしたか)。

    大文字小文字・記号・空白の違いは無視する（8:45 と 8.45、e-mail と email は同じ）。
    6 文字以上の答えは、1 文字の誤り（抜け・余分・入れ替え）までを正解にする。
    """
    got = _norm_answer(text or "")
    if not got:
        return False, False
    cands = [_norm_answer(c) for c in [answer_text, *accept] if _norm_answer(c)]
    if got in cands:
        return True, False
    if any(len(c) >= 6 and not c.isdigit() and _osa(got, c) <= 1 for c in cands):
        return True, True
    return False, False


def script(conn: sqlite3.Connection, content: Content, token: str) -> dict[str, Any]:
    """答える前にスクリプトを見る。この音声の解答は実力の推定に使わない（hinted）。"""
    row = conn.execute("SELECT payload FROM pending WHERE token=?", (token,)).fetchone()
    if row is None:
        raise LookupError("この問題はすでに回答済みか、期限切れです")
    p = json.loads(row["payload"])
    rec = content.lsets.get(p.get("set_id", ""))
    if rec is None:
        raise LookupError("この問題は教材から削除されました")
    p["hinted"] = True
    conn.execute("UPDATE pending SET payload=? WHERE token=?", (json.dumps(p, ensure_ascii=False), token))
    conn.commit()
    return {"transcript": transcript(rec.set, reveal_choices=False)}


def transcript(ls: Any, reveal_choices: bool = True) -> list[dict[str, Any]]:
    def who(name: str) -> dict[str, Any]:
        sp = ls.speakers[name]
        return {"speaker": name, "accent": ACCENT_JA[sp.accent], "gender": "女性" if sp.gender == "female" else "男性"}

    out = [{**who(ln.speaker), "text": ln.text} for ln in ls.lines]
    if ls.type == "part2" and reveal_choices and ls.responder:
        for i, c in enumerate(ls.questions[0].choices):
            out.append({**who(ls.responder), "text": c, "label": "ABC"[i]})
    return out


def answer(
    conn: sqlite3.Connection,
    content: Content,
    settings: dict[str, Any],
    token: str,
    now: datetime,
    answers: list[Any],
    plays: int = 1,
    rate: float = 1.0,
    response_ms: Any = None,
) -> dict[str, Any]:
    p = pop_pending(conn, token)
    if p is None or p.get("type") != "listening":
        raise LookupError("この問題はすでに回答済みか、期限切れです")
    rec = content.lsets.get(p["set_id"])
    if rec is None:
        raise LookupError("この問題は教材から削除されました")
    ls = rec.set
    ms = clamp_ms(response_ms)
    if ms is None:
        ms = clamp_ms((now - parse_iso(p["_shown_at"])).total_seconds() * 1000)
    plays = max(1, min(int(plays or 1), 20))
    rate = min(SPEEDS, key=lambda s: abs(s - float(rate or 1.0)))
    hinted = bool(p.get("hinted"))
    card_used = False
    results = []
    mastered: list[str] = []
    for i, q in enumerate(ls.questions):
        given = answers[i] if i < len(answers) else None
        text, idx, near = None, None, False
        if ls.type == "lc_dictation":
            text = str(given or "")[:200]
            correct, near = judge_typed(text, q.answer_text or "", q.accept)
            chosen = text or None
        else:
            try:
                idx = int(given) if given is not None and 0 <= int(given) < len(q.choices) else None
            except (TypeError, ValueError):
                idx = None
            correct = idx == q.answer
            chosen = q.choices[idx] if idx is not None else None
        card_id = None
        if p.get("card_id") and not card_used and q.skill == p.get("focus"):
            card_id, card_used = p["card_id"], True
        row = {
            "at": iso(now),
            "study_day": study_day(now),
            "kind": "listening",
            "mode": p["mode"],
            "card_id": card_id,
            "item_id": ls.question_id(i),
            "facet": None,
            "chosen": chosen,
            "correct": int(correct),
            "response_ms": ms,
            "hinted": int(hinted),
            "payload": {"chosen_index": idx, "plays": plays, "rate": rate, "near": near},
        }
        store.insert_attempt(conn, row)
        result = apply_attempt(conn, content, settings, row)
        mastered += result.get("mastered", [])
        kc = content.lkcs.get(q.skill)
        before, after = result.get("changes", {}).get(q.skill, (None, None))
        results.append(
            {
                "index": i,
                "correct": correct,
                "near": near,
                "chosen": idx,
                "text": text,
                "answer": q.answer,
                "answer_text": q.answer_text,
                "question": q.question,
                "question_ja": q.question_ja,
                "choices": q.choices,
                "blank": q.blank,
                "explanation": q.explanation_ja,
                "skill": {
                    "id": q.skill, "name": kc.name if kc else q.skill, "summary": kc.summary if kc else "",
                    "p_before": before, "p_after": after,
                },
            }
        )
    conn.commit()
    fb: dict[str, Any] = {
        "set_id": ls.id,
        "type": ls.type,
        "results": results,
        "n_correct": sum(r["correct"] for r in results),
        "transcript": transcript(ls),
        "translation": ls.translation_ja,
        "hinted": hinted,
        "plays": plays,
        "seconds": round(ms / 1000, 1) if ms is not None else None,
    }
    if mastered:
        fb["mastered"] = [content.lkcs[k].name for k in dict.fromkeys(mastered) if k in content.lkcs]
    return fb


# --------------------------------------------------------------------------- 学習状況


def summary(conn: sqlite3.Connection, content: Content, settings: dict[str, Any]) -> dict[str, Any]:
    """ホームと学習状況の画面用：技能ごとの習熟と、音声の用意の状況。"""
    have = available_keys()
    sets = playable_sets(conn, content, settings, have)
    by_skill = questions_by_skill(content, sets)
    states = mastery.load_kc_states(conn)
    views = mastery.kc_views(content, states, content.lkcs, by_skill)
    types = enabled_types(settings)
    approved = [sid for sid, r in content.lsets.items() if r.set.status == "approved" and r.set.type in types]
    # 設定で外した種類でしか問わない技能（書き取りを外したときの「語句を書き取る」など）は、習熟の一覧と平均に入れない
    used = {q.skill for sid in approved for q in content.lsets[sid].set.questions}
    off = {q.skill for r in content.lsets.values() for q in r.set.questions} - used
    lkcs = {k: kc for k, kc in content.lkcs.items() if k not in off}
    needed = {c.key for sid in approved for c in content.lclips.get(sid, [])}
    missing = needed - have
    packs = audio.missing_packs(needed, content.audio_manifest)
    cats = []
    for cat in content.lcategories:
        skills = []
        for kc_id, kc in lkcs.items():
            if kc.category != cat.id:
                continue
            v = views[kc_id]
            skills.append({"id": kc_id, "name": kc.name, "p": v.p, "n": v.n, "status": v.status, "items": v.items_total})
        cats.append({"id": cat.id, "name": cat.name, "skills": skills})
    total_w = sum(kc.weight for kc in lkcs.values()) or 1.0
    overall = sum(kc.weight * views[k].p for k, kc in lkcs.items()) / total_w if lkcs else 0.0
    answered = conn.execute("SELECT COUNT(*) FROM attempts WHERE kind='listening'").fetchone()[0]
    return {
        "categories": cats,
        "overall": overall,
        "answered": answered,
        "sets_total": len(approved),
        "sets_playable": len(sets),
        "clips_needed": len(needed),
        "clips_missing": len(missing),
        "packs_missing": sorted(packs),
        "pack_bytes": sum(content.audio_packs[n].bytes for n in packs if n in content.audio_packs),
        "fetch": audio.FETCH.snapshot(),
    }
