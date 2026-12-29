"""語彙の出題：次のカードの選択、問題の組み立て（出題形式は formats.py）、採点。

1 日の上限は設けない。期限が来た復習を優先し、復習 4 問ごとに新出語を 1 つ混ぜる。
復習が無ければ新出語を続けて出す。
"""

from __future__ import annotations

import json
import random
import re
import sqlite3
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from toeic import store
from toeic.config import study_day
from toeic.content.loader import Content
from toeic.engine import formats, srs
from toeic.engine.apply import apply_attempt
from toeic.engine.common import (
    clamp_ms,
    humanize_interval,
    iso,
    parse_iso,
    pop_pending,
    put_pending,
)
from toeic.models import BLANK, POS_JA, Lexeme, Sense

LEARN_AHEAD = timedelta(minutes=20)
NEW_EVERY = 4  # 復習 4 問ごとに新出語を 1 つ混ぜる

_cache: dict[tuple, Any] = {}


def deck_order(content: Content, settings: dict[str, Any]) -> list[list[str]]:
    """新出語を出すデッキの優先順。1 つの要素が 1 つの順位で、"tsl+ai" のように + でつないだデッキは同じ順位で交互に出す。"""
    out: list[list[str]] = []
    seen: set[str] = set()
    for entry in settings["vocab_decks"]:
        if entry.strip() == "book:*":
            groups = [[f"book:{b}"] for b in sorted(content.books)]  # 本は 1 冊ずつ順に
        else:
            group: list[str] = []
            for part in (p.strip() for p in entry.split("+")):
                group += [f"book:{b}" for b in sorted(content.books)] if part == "book:*" else [part] if part else []
            groups = [group]
        for g in groups:
            g = [d for d in dict.fromkeys(g) if d not in seen]
            if g:
                out.append(g)
                seen.update(g)
    return out


def _deck_sizes(content: Content) -> dict[str, int]:
    key = ("sizes", id(content))
    if key not in _cache:
        sizes: dict[str, int] = {}
        for lx in content.lexemes.values():
            for d, r in lx.decks.items():
                sizes[d] = max(sizes.get(d, 1), r or 1)
        _cache[key] = sizes
    return _cache[key]


def sense_queue(content: Content, settings: dict[str, Any]) -> list[str]:
    """新出語の順番。デッキの優先順 → 第 1 語義 → デッキ内の順位（頻度・書籍の番号）。

    同じ順位のデッキ（"tsl+ai"）は、デッキ内の順位を全体に対する割合にして混ぜる（大きいデッキも小さいデッキも同じ速さで進む）。
    """
    order = deck_order(content, settings)
    key = ("queue", id(content), tuple(tuple(g) for g in order))
    if key in _cache:
        return _cache[key]
    idx = {d: i for i, g in enumerate(order) for d in g}
    sizes = _deck_sizes(content)
    keyed = []
    for lx in content.lexemes.values():
        ranks = [(idx[d], (r if r is not None else 10**6) / sizes.get(d, 1)) for d, r in lx.decks.items() if d in idx]
        if not ranks:
            continue
        di, rank = min(ranks)
        for si, s in enumerate(lx.senses):
            keyed.append((di, si > 0, rank, si, s.id))
    keyed.sort()
    _cache[key] = [k[-1] for k in keyed]
    return _cache[key]


def _pos_index(content: Content) -> dict[tuple[str, str], list[tuple[int, str]]]:
    """(品詞, デッキ) → そのデッキでの順位と語義 id。"""
    key = ("pos", id(content))
    if key not in _cache:
        index: dict[tuple[str, str], list[tuple[int, str]]] = {}
        for lx in content.lexemes.values():
            for d, r in lx.decks.items():
                for s in lx.senses:
                    index.setdefault((lx.pos, d), []).append((r if r is not None else 10**6, s.id))
        for v in index.values():
            v.sort()
        _cache[key] = index
    return _cache[key]


def _terms(ja: str) -> set[str]:
    return {t.strip() for t in re.split(r"[，,、;；/]", ja) if t.strip()}


def _overlaps(a: str, b: str) -> bool:
    ta, tb = _terms(a), _terms(b)
    if ta & tb:
        return True
    return any(x in y or y in x for x in ta for y in tb if min(len(x), len(y)) >= 2)


def pick_distractors(
    content: Content, lx: Lexeme, sense: Sense, rng: random.Random, confusers: list[str], n: int = 3
) -> list[str]:
    """同じ品詞・同じデッキの近い順位から、意味が重ならない語義を選ぶ。過去に混同した語を優先して混ぜる。"""
    family = {f.lemma.lower() for f in lx.family} | {lx.lemma.lower()}
    chosen_lemmas: set[str] = set()
    chosen: list[str] = []

    def ok(sid: str) -> bool:
        if sid not in content.senses or sid in chosen:
            return False
        olx, osense = content.senses[sid]
        if olx.id == lx.id or olx.lemma.lower() in family or olx.lemma.lower() in chosen_lemmas:
            return False
        if _overlaps(osense.ja, sense.ja):
            return False
        return not any(_overlaps(osense.ja, content.senses[c][1].ja) for c in chosen)

    def take(sid: str) -> None:
        chosen.append(sid)
        chosen_lemmas.add(content.senses[sid][0].lemma.lower())

    for c in confusers:
        if len(chosen) >= 1:
            break
        if ok(c):
            take(c)
    index = _pos_index(content)
    near: list[tuple[int, str]] = []
    for d, r in lx.decks.items():  # 語の入っているデッキごとに、順位の近い語
        mine = r if r is not None else 10**6
        near += sorted(index.get((lx.pos, d), []), key=lambda t: abs(t[0] - mine))[:80]
    if not near:
        near = [t for (pos, _), v in index.items() if pos == lx.pos for t in v][:80]
    rng.shuffle(near)
    for _, sid in near:
        if len(chosen) >= n:
            break
        if ok(sid):
            take(sid)
    if len(chosen) < n:  # 品詞が少ないとき
        all_senses = list(content.senses)
        rng.shuffle(all_senses)
        for sid in all_senses:
            if len(chosen) >= n:
                break
            if ok(sid):
                take(sid)
    return chosen


def normalize_answer(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "").strip().lower()
    s = re.sub(r"\s+", " ", s)
    return s.strip(" .,!?;:\"'")


def _lexeme_info(content: Content, sense_id: str) -> dict[str, Any]:
    lx, s = content.senses[sense_id]
    return {
        "lemma": lx.lemma,
        "pos": lx.pos,
        "pos_ja": POS_JA.get(lx.pos, ""),
        "ja": s.ja,
        "en": s.en,
        "example": s.example,
        "example_ja": s.example_ja,
        "other_senses": [o.ja for o in lx.senses if o.id != s.id],
        "forms": lx.forms,
        "family": [f"{f.lemma}（{POS_JA.get(f.pos, '')}）" for f in lx.family],
        "collocations": lx.collocations,
        "ref_ja": None if lx.enriched else lx.ref_ja,
        "decks": list(lx.decks),
        "level": lx.level,
    }


# --------------------------------------------------------------------------- 選択


def _today_rows(conn: sqlite3.Connection, day: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT card_id, facet, mode FROM attempts WHERE kind='vocab' AND study_day=? ORDER BY id", (day,)
    ).fetchall()


def active_cards(settings: dict[str, Any]) -> str:
    """出題する単語カードの SQL の条件（設定で外した段階のカードを、復習待ちの数に入れない）。"""
    facets = formats.active_facets(formats.enabled_formats(settings))
    return "kind='vocab' AND facet IN ({})".format(", ".join(f"'{f}'" for f in facets))


def day_summary(conn: sqlite3.Connection, content: Content, settings: dict[str, Any], now: datetime) -> dict[str, Any]:
    day = study_day(now)
    rows = _today_rows(conn, day)
    new_today = conn.execute(
        "SELECT COUNT(*) FROM cards WHERE kind='vocab' AND facet='recognize' AND created_day=?", (day,)
    ).fetchone()[0]
    due_now = conn.execute(f"SELECT COUNT(*) FROM cards WHERE {active_cards(settings)} AND due<=?", (iso(now),)).fetchone()[0]
    return {
        "day": day,
        "reviews_today": sum(1 for r in rows if r["mode"] in ("review", "learn")),
        "new_today": new_today,
        "due_now": due_now,
    }


def _next_new_sense(conn: sqlite3.Connection, content: Content, settings: dict[str, Any]) -> str | None:
    have = {r[0] for r in conn.execute("SELECT ref FROM cards WHERE kind='vocab' AND facet='recognize'")}
    for sid in sense_queue(content, settings):
        if sid not in have:
            return sid
    return None


def next_question(
    conn: sqlite3.Connection,
    content: Content,
    settings: dict[str, Any],
    now: datetime,
    rng: random.Random | None = None,
    audio: bool = False,
) -> dict[str, Any] | None:
    """次の 1 問。audio=True はブラウザが英語を読み上げられるとき（聞き取りの形式を使う）。"""
    rng = rng or random.Random()
    enabled = formats.enabled_formats(settings)
    facets = formats.active_facets(enabled)
    rows = _today_rows(conn, study_day(now))
    facets_today: dict[str, set[str]] = {}
    for r in rows:
        facets_today.setdefault(r["card_id"].split("|")[0], set()).add(r["facet"])
    since_new = len(rows)
    for i, r in enumerate(reversed(rows)):
        if r["mode"] in ("intro", "intro_known"):
            since_new = i
            break

    def eligible(r: sqlite3.Row) -> bool:
        sense = r["ref"]
        if sense not in content.senses:
            return False
        if facets_today.get(sense, set()) - {r["facet"]}:
            return False  # 同じ語の別の段階は同じ日に出さない（答えを見たばかりになるので）
        if r["facet"] not in facets:
            return False  # 設定で形式をすべて外した段階
        return not (r["facet"] == "use" and not formats.use_available(content, sense, enabled))

    due = [
        r
        for r in conn.execute(
            "SELECT * FROM cards WHERE kind='vocab' AND due<=? ORDER BY due LIMIT 400", (iso(now),)
        ).fetchall()
        if eligible(r)
    ]
    new_sense = _next_new_sense(conn, content, settings)
    if new_sense and (not due or since_new >= NEW_EVERY):
        return _build_intro(conn, content, new_sense, now)
    if due:
        return _build_review(conn, content, due[0], now, rng, audio, enabled)
    ahead = [
        r
        for r in conn.execute(
            "SELECT * FROM cards WHERE kind='vocab' AND due<=? ORDER BY due LIMIT 50", (iso(now + LEARN_AHEAD),)
        ).fetchall()
        if eligible(r)
    ]
    if ahead:
        return _build_review(conn, content, ahead[0], now, rng, audio, enabled)
    return None


def _build_intro(conn: sqlite3.Connection, content: Content, sense_id: str, now: datetime) -> dict[str, Any]:
    card_id = srs.vocab_card_id(sense_id, "recognize")
    token = put_pending(conn, {"type": "intro", "card_id": card_id, "sense_id": sense_id}, now)
    return {
        "kind": "vocab",
        "type": "intro",
        "token": token,
        "facet": "recognize",
        "speak": content.senses[sense_id][0].lemma,
        **_lexeme_info(content, sense_id),
    }


# --------------------------------------------------------------------------- 出題形式ごとの組み立て


@dataclass
class Ctx:
    conn: sqlite3.Connection
    content: Content
    card: sqlite3.Row
    lx: Lexeme
    sense: Sense
    sense_id: str
    rng: random.Random

    def confusers(self) -> list[str]:
        """このカードで過去に選んでしまった誤答の語義（優先して選択肢に混ぜる）。"""
        out = []
        for r in self.conn.execute(
            "SELECT payload FROM attempts WHERE card_id=? AND correct=0 ORDER BY id DESC LIMIT 5", (self.card["card_id"],)
        ):
            cs = json.loads(r["payload"]).get("chosen_sense")
            if cs:
                out.append(cs)
        return out

    @property
    def pos_ja(self) -> str:
        return POS_JA.get(self.lx.pos, "")


Built = tuple[dict[str, Any], dict[str, Any]]  # (ブラウザに送る問題, サーバに残す正解など)


def _meaning_choices(c: Ctx) -> tuple[list[str], list[str], int]:
    ds = pick_distractors(c.content, c.lx, c.sense, c.rng, c.confusers())
    senses = [c.sense_id, *ds]
    c.rng.shuffle(senses)
    return [c.content.senses[s][1].ja for s in senses], senses, senses.index(c.sense_id)


def _mcq(public: dict[str, Any], choices: list[str], answer: int, choice_senses: list[str | None] | None = None) -> Built:
    return (
        {"type": "mcq", "choices": choices, **public},
        {"type": "mcq", "choices": choices, "answer": answer, "choice_senses": choice_senses},
    )


def _typing(public: dict[str, Any], accept: list[str], answer_text: str) -> Built:
    return (
        {"type": "typing", "length": len(answer_text), **public},
        {"type": "typing", "accept": sorted({normalize_answer(a) for a in accept}), "answer_text": answer_text},
    )


def _hint(word: str) -> str:
    return " ".join(ch if i == 0 or not ch.isalpha() else "_" for i, ch in enumerate(word))


def _reveal(word: str) -> str:
    return word[: max(2, len(word) // 2)]


def _match_case(word: str, like: str) -> str:
    return word[:1].upper() + word[1:] if like[:1].isupper() and word[:1].islower() else word


def b_meaning(c: Ctx) -> Built | None:
    choices, senses, ans = _meaning_choices(c)
    return _mcq({"prompt": c.lx.lemma, "sub": c.pos_ja, "speak": c.lx.lemma}, choices, ans, senses)


def b_listen(c: Ctx) -> Built | None:
    choices, senses, ans = _meaning_choices(c)
    return _mcq({"listen": True, "speak": c.lx.lemma, "sub": "読み上げた英語の意味を選んでください"}, choices, ans, senses)


def b_context(c: Ctx) -> Built | None:
    span = formats.find_example(c.lx, c.sense)
    if span is None:
        return None
    choices, senses, ans = _meaning_choices(c)
    return _mcq(
        {"context": {"before": span.before, "word": span.surface, "after": span.after}, "sub": "色の付いた語の、この文での意味は？"},
        choices,
        ans,
        senses,
    )


def b_judge(c: Ctx) -> Built | None:
    show_true = c.rng.random() < 0.5
    if show_true:
        shown, shown_sense = c.sense.ja, None
    else:
        ds = pick_distractors(c.content, c.lx, c.sense, c.rng, c.confusers(), n=1)
        if not ds:
            return None
        shown_sense = ds[0]
        shown = c.content.senses[shown_sense][1].ja
    choices = ["○ 合っている", "× ちがう"]
    public, pending = _mcq(
        {"prompt": c.lx.lemma, "sub": c.pos_ja, "statement": shown, "speak": c.lx.lemma},
        choices,
        0 if show_true else 1,
        [shown_sense, None],  # 違う意味に「○」と答えたら、その語義と混同している
    )
    public["type"] = "judge"
    return public, pending


def b_pick_en(c: Ctx) -> Built | None:
    ds = pick_distractors(c.content, c.lx, c.sense, c.rng, c.confusers())
    if len(ds) < 3:
        return None
    senses = [c.sense_id, *ds]
    c.rng.shuffle(senses)
    choices = [c.content.senses[s][0].lemma for s in senses]
    return _mcq(
        {"prompt": c.sense.ja, "prompt_ja": True, "sub": c.pos_ja, "en_choices": True},
        choices,
        senses.index(c.sense_id),
        senses,
    )


def b_scramble(c: Ctx) -> Built | None:
    lemma = c.lx.lemma
    words = " " in lemma
    tiles = lemma.split() if words else list(lemma)
    if len(tiles) < 3:
        return None
    shuffled = tiles[:]
    for _ in range(20):
        c.rng.shuffle(shuffled)
        if shuffled != tiles:
            break
    public, pending = _typing(
        {"prompt": c.sense.ja, "prompt_ja": True, "sub": c.pos_ja, "tiles": shuffled, "joiner": " " if words else ""},
        [lemma],
        lemma,
    )
    public["type"] = "scramble"
    return public, pending


def b_spell(c: Ctx) -> Built | None:
    lemma = c.lx.lemma
    return _typing(
        {"prompt": c.sense.ja, "prompt_ja": True, "sub": c.pos_ja, "hint": _hint(lemma), "reveal": _reveal(lemma)},
        [lemma, *c.lx.forms],
        lemma,
    )


def b_dictation(c: Ctx) -> Built | None:
    lemma = c.lx.lemma
    return _typing(
        {"listen": True, "speak": lemma, "prompt": "読み上げた英語を書いてください", "sub": "", "hint": _hint(lemma), "reveal": _reveal(lemma)},
        [lemma],
        lemma,
    )


def _ending(surface: str, lemma: str) -> str | None:
    s = surface.lower()
    if s == lemma.lower():
        return ""
    for end in ("ing", "ed", "es", "s"):
        if s.endswith(end):
            return end
    return None  # 不規則変化（went など）：選択肢をそろえられない


def _like_form(lx: Lexeme, ending: str) -> str | None:
    if ending == "":
        return lx.lemma
    for f in lx.forms:
        if f.lower() != lx.lemma.lower() and f.lower().endswith(ending):
            return f
    return None


def b_cloze(c: Ctx) -> Built | None:
    span = formats.find_example(c.lx, c.sense)
    if span is None:
        return None
    ending = _ending(span.surface, c.lx.lemma)
    if ending is None:
        return None
    words: list[str] = []
    used: list[str] = []
    for sid in pick_distractors(c.content, c.lx, c.sense, c.rng, c.confusers(), n=8):
        w = _like_form(c.content.senses[sid][0], ending)
        if w and w.lower() not in {x.lower() for x in words} and w.lower() != span.surface.lower():
            words.append(_match_case(w, span.surface))
            used.append(sid)
        if len(words) >= 3:
            break
    if len(words) < 3:
        return None
    pairs = [(span.surface, c.sense_id), *zip(words, used, strict=True)]
    c.rng.shuffle(pairs)
    choices = [w for w, _ in pairs]
    return _mcq(
        {"prompt": span.before + BLANK + span.after, "stem_style": True, "translation": span.translation, "en_choices": True},
        choices,
        choices.index(span.surface),
        [s for _, s in pairs],
    )


def b_cloze_type(c: Ctx) -> Built | None:
    span = formats.find_example(c.lx, c.sense)
    if span is None:
        return None
    word = span.surface
    return _typing(
        {
            "prompt": span.before + BLANK + span.after,
            "stem_style": True,
            "translation": span.translation,
            "hint": _hint(word),
            "reveal": _reveal(word),
        },
        [word],
        word,
    )


def b_family(c: Ctx) -> Built | None:
    span = formats.find_example(c.lx, c.sense)
    if span is None:
        return None
    fam = formats.family_choices(c.lx, span)
    if len(fam) < 2:
        return None
    c.rng.shuffle(fam)
    choices = [span.surface, *(_match_case(w, span.surface) for w in fam[:3])]
    c.rng.shuffle(choices)
    return _mcq(
        {"prompt": span.before + BLANK + span.after, "stem_style": True, "en_choices": True, "sub": "品詞に注意して、空所に入る語を選んでください"},
        choices,
        choices.index(span.surface),
    )


def b_item(c: Ctx) -> Built | None:
    flagged = {r[0] for r in c.conn.execute("SELECT DISTINCT item_id FROM item_flags WHERE resolved=0")}
    item_ids = [i for i in c.content.items_by_sense.get(c.sense_id, []) if i not in flagged]
    if not item_ids:
        return None
    seen = {
        r["item_id"]: r["m"]
        for r in c.conn.execute(
            f"SELECT item_id, MAX(id) AS m FROM attempts WHERE item_id IN ({','.join('?' * len(item_ids))}) GROUP BY item_id",
            item_ids,
        )
    }
    item_id = sorted(item_ids, key=lambda i: (seen.get(i, -1), c.rng.random()))[0]
    item = c.content.items[item_id].item
    public, pending = _mcq({"prompt": item.stem, "stem_style": True, "en_choices": True, "item_id": item_id}, item.choices, item.answer)
    pending["item_id"] = item_id
    return public, pending


BUILDERS: dict[str, Callable[[Ctx], Built | None]] = {
    "meaning": b_meaning,
    "listen": b_listen,
    "context": b_context,
    "judge": b_judge,
    "pick_en": b_pick_en,
    "scramble": b_scramble,
    "spell": b_spell,
    "dictation": b_dictation,
    "cloze": b_cloze,
    "cloze_type": b_cloze_type,
    "family": b_family,
    "item": b_item,
}


def _last_format(conn: sqlite3.Connection, where: str, args: tuple) -> str | None:
    r = conn.execute(
        f"SELECT payload, facet FROM attempts WHERE {where} AND mode NOT IN ('intro','intro_known') ORDER BY id DESC LIMIT 1",
        args,
    ).fetchone()
    return formats.format_of(json.loads(r["payload"]), r["facet"]) if r else None


def _build_review(
    conn: sqlite3.Connection,
    content: Content,
    card: sqlite3.Row,
    now: datetime,
    rng: random.Random,
    audio: bool = False,
    enabled: set[str] | None = None,
) -> dict[str, Any]:
    sense_id, facet = card["ref"], card["facet"]
    lx, sense = content.senses[sense_id]
    mode = "review" if card["state"] == 2 else "learn"
    settled = card["state"] == 2 and (card["stability"] or 0) >= 7
    available = formats.material(content, sense_id) | ({"audio"} if audio else set())
    avoid = (
        _last_format(conn, "card_id=?", (card["card_id"],)),
        _last_format(conn, "kind='vocab'", ()),
    )
    ctx = Ctx(conn, content, card, lx, sense, sense_id, rng)
    enabled = set(formats.FORMATS) if enabled is None else enabled
    built, fmt = None, "meaning"
    for fmt in [*formats.choose_formats(facet, available, settled, rng, avoid, enabled=enabled), "meaning"]:
        built = BUILDERS[fmt](ctx)
        if built:
            break
    assert built is not None  # 最後の「意味を選ぶ」は必ず作れる
    public, pending = built
    pending.update(
        card_id=card["card_id"],
        facet=facet,
        mode=mode,
        sense_id=sense_id,
        format=fmt,
        item_id=pending.get("item_id") or f"tpl:{fmt}:{sense_id}",
    )
    token = put_pending(conn, pending, now)
    return {
        "kind": "vocab",
        "facet": facet,
        "facet_ja": srs.FACET_JA[facet],
        "format": fmt,
        "format_name": formats.format_name(fmt),
        "mode": mode,
        "token": token,
        "sub": "",
        **public,
    }


# --------------------------------------------------------------------------- 採点


def answer(
    conn: sqlite3.Connection,
    content: Content,
    settings: dict[str, Any],
    token: str,
    now: datetime,
    choice: int | None = None,
    text: str | None = None,
    response_ms: Any = None,
    hinted: bool = False,
    known: bool = False,
) -> dict[str, Any]:
    p = pop_pending(conn, token)
    if p is None:
        raise LookupError("この問題はすでに回答済みか、期限切れです")
    ms = clamp_ms(response_ms)
    if ms is None:
        ms = clamp_ms((now - parse_iso(p["_shown_at"])).total_seconds() * 1000)
    sense_id = p["sense_id"]
    if sense_id not in content.senses:
        raise LookupError("この語は教材から削除されました")
    row: dict[str, Any] = {
        "at": iso(now),
        "study_day": study_day(now),
        "kind": "vocab",
        "card_id": p["card_id"],
        "facet": p.get("facet", "recognize"),
        "response_ms": ms,
        "hinted": int(bool(hinted)),
    }
    fmt = p.get("format")
    if p["type"] == "intro":
        row.update(mode="intro_known" if known else "intro", item_id=None, chosen=None, correct=1, payload={})
    elif p["type"] == "mcq":
        valid = choice is not None and 0 <= int(choice) < len(p["choices"])
        idx = int(choice) if valid else None
        correct = idx == p["answer"]
        payload: dict[str, Any] = {"format": fmt, "choices": p["choices"], "answer": p["answer"], "chosen_index": idx}
        if idx is not None and p.get("choice_senses") and p["choice_senses"][idx] and not correct:
            payload["chosen_sense"] = p["choice_senses"][idx]
        row.update(
            mode=p["mode"],
            item_id=p["item_id"],
            chosen=p["choices"][idx] if idx is not None else None,
            correct=int(correct),
            payload=payload,
        )
    else:
        given = normalize_answer(text or "")
        correct = bool(given) and given in p["accept"]
        row.update(
            mode=p["mode"], item_id=p["item_id"], chosen=text or None, correct=int(correct), payload={"format": fmt}
        )
    store.insert_attempt(conn, row)
    result = apply_attempt(conn, content, settings, row)
    conn.commit()

    info = _lexeme_info(content, sense_id)
    fb: dict[str, Any] = {"correct": bool(row["correct"]), "info": info, "mode": row["mode"]}
    if fmt:
        fb["format_name"] = formats.format_name(fmt)
    if p["type"] == "mcq":
        fb["answer"] = p["answer"]
        fb["chosen"] = row["payload"].get("chosen_index")
        if not p["item_id"].startswith("tpl:"):
            item = content.items[p["item_id"]].item
            fb["explanation"] = item.explanation_ja
            fb["translation"] = item.translation_ja
            fb["item_id"] = item.id
    if p["type"] == "typing":
        fb["answer_text"] = p["answer_text"]
    if "due" in result:
        fb["next_review"] = humanize_interval(parse_iso(result["due"]) - now)
    if result.get("unlocked"):
        fb["unlocked"] = srs.FACET_JA[result["unlocked"]]
    return fb
