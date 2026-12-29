"""語彙の出題：次のカードの選択、問題の組み立て（出題形式は formats.py）、採点。

1 日の上限は設けない。期限が来た復習を優先し、復習 vocab_new_every 問ごとに新しい語を 1 つ混ぜる。
復習が無ければ新しい語を続けて出す。新しい語は、意味を見せる前にいきなり出題する（知っている語に時間を使わない）。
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
KANJI = re.compile(r"[一-龥]")
LOOKALIKE_MIN = 0.35  # つづりが似ているとみなす、文字の並びの重なり（0〜1）
NEW_MODES = ("new", "intro", "intro_known")  # 新しい語の最初の 1 回（intro・intro_known は以前の確認の画面）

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


def _similar(a: Lexeme, a_ja: str, b: Lexeme, b_ja: str) -> bool:
    """意味が近く、並べると正解が 2 つに見えうる語か。

    訳の重なりに加え、片方の訳がもう片方の英和辞書の原文に出てくるか（expense「経費」と expenditure「支出」など）を見る。
    つづりの出だしが同じ語は語源も同じことが多いので、訳の漢字が 1 字でも重なれば近いとみなす。
    """
    if _overlaps(a_ja, b_ja):
        return True
    for ja, ref in ((a_ja, b.ref_ja), (b_ja, a.ref_ja)):
        if ref and any(len(t) >= 2 and t in ref for t in (x.strip("〜~のにをする") for x in _terms(ja))):
            return True
    same_root = a.lemma[:4].lower() == b.lemma[:4].lower()
    return same_root and bool(set(KANJI.findall(a_ja)) & set(KANJI.findall(b_ja)))


def _grams(lemma: str) -> set[str]:
    w = f"^{lemma.lower()}$"
    return {w[i : i + n] for n in (2, 3) for i in range(len(w) - n + 1)}


def _lookalikes(content: Content, lx: Lexeme, n: int = 6) -> list[str]:
    """つづりの似た、同じ品詞の語の第 1 語義（似ている順）。adapt と adopt、personal と personnel など。"""
    key = ("grams", id(content))
    if key not in _cache:
        index: dict[str, list[tuple[str, set[str]]]] = {}
        for o in content.lexemes.values():
            index.setdefault(o.pos, []).append((o.senses[0].id, _grams(o.lemma)))
        _cache[key] = index
    mine = _grams(lx.lemma)
    scored = []
    for sid, g in _cache[key].get(lx.pos, []):
        score = 2 * len(mine & g) / (len(mine) + len(g))
        if score >= LOOKALIKE_MIN and content.senses[sid][0].id != lx.id:
            scored.append((-score, sid))
    return [sid for _, sid in sorted(scored)[:n]]


def pick_distractors(
    content: Content, lx: Lexeme, sense: Sense, rng: random.Random, confusers: list[str], n: int = 3, hard: int = 0
) -> list[str]:
    """意味が重ならない語義を選ぶ。以前に選んでしまった語（2 つまで）→ つづりの似た語（hard 個）→ 同じ品詞で順位の近い語。"""
    family = {f.lemma.lower() for f in lx.family} | {lx.lemma.lower()}
    chosen_lemmas: set[str] = set()
    chosen: list[str] = []

    def ok(sid: str) -> bool:
        if sid not in content.senses or sid in chosen:
            return False
        olx, osense = content.senses[sid]
        if olx.id == lx.id or olx.lemma.lower() in family or olx.lemma.lower() in chosen_lemmas:
            return False
        if _similar(lx, sense.ja, olx, osense.ja):
            return False
        return not any(_overlaps(osense.ja, content.senses[c][1].ja) for c in chosen)

    def take(sid: str) -> None:
        chosen.append(sid)
        chosen_lemmas.add(content.senses[sid][0].lemma.lower())

    for c in confusers:
        if len(chosen) >= min(2, n):
            break
        if ok(c):
            take(c)
    alike = _lookalikes(content, lx) if hard else []
    rng.shuffle(alike)
    goal = min(n, max(len(chosen), hard))
    for c in alike:
        if len(chosen) >= goal:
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
    return conn.execute("SELECT mode FROM attempts WHERE kind='vocab' AND study_day=? ORDER BY id", (day,)).fetchall()


def day_summary(conn: sqlite3.Connection, content: Content, settings: dict[str, Any], now: datetime) -> dict[str, Any]:
    day = study_day(now)
    rows = _today_rows(conn, day)
    new_today = conn.execute("SELECT COUNT(*) FROM cards WHERE kind='vocab' AND created_day=?", (day,)).fetchone()[0]
    due_now = conn.execute("SELECT COUNT(*) FROM cards WHERE kind='vocab' AND due<=?", (iso(now),)).fetchone()[0]
    return {
        "day": day,
        "reviews_today": sum(1 for r in rows if r["mode"] in ("review", "learn")),
        "new_today": new_today,
        "due_now": due_now,
    }


def _next_new_sense(conn: sqlite3.Connection, content: Content, settings: dict[str, Any]) -> str | None:
    have = {r[0] for r in conn.execute("SELECT ref FROM cards WHERE kind='vocab'")}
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
    rows = _today_rows(conn, study_day(now))
    # 前の新しい語のあとに解いた復習の数。覚えかけの確認は数えない（数えると、たまった復習が進まない）
    last_new = max((i for i, r in enumerate(rows) if r["mode"] in NEW_MODES), default=-1)
    since_new = sum(r["mode"] == "review" for r in rows[last_new + 1 :])

    def first_card(until: datetime) -> sqlite3.Row | None:
        # 覚えかけの語（1 分後・10 分後の確認）を先に。復習がたまっていても後回しにしない
        cur = conn.execute("SELECT * FROM cards WHERE kind='vocab' AND due<=? ORDER BY state=2, due", (iso(until),))
        return next((r for r in cur if r["ref"] in content.senses), None)

    due = first_card(now)
    if due is None or since_new >= settings["vocab_new_every"]:
        new_sense = _next_new_sense(conn, content, settings)
        if new_sense:
            return _build_new(conn, content, new_sense, now, rng, audio, enabled)
    card = due or first_card(now + LEARN_AHEAD)
    return _build_review(conn, content, card, now, rng, audio, enabled) if card is not None else None


def _build_new(
    conn: sqlite3.Connection,
    content: Content,
    sense_id: str,
    now: datetime,
    rng: random.Random,
    audio: bool = False,
    enabled: set[str] | None = None,
) -> dict[str, Any]:
    """新しい語の最初の 1 問。つづりを見て答える「意味を選ぶ」を優先する。"""
    card = {"card_id": srs.vocab_card_id(sense_id), "ref": sense_id, "state": None, "stability": None}
    return _build_review(conn, content, card, now, rng, audio, enabled)


# --------------------------------------------------------------------------- 出題形式ごとの組み立て


@dataclass
class Ctx:
    conn: sqlite3.Connection
    content: Content
    card: Any  # cards の行（新しい語では、まだ行が無いので同じ項目の dict）
    lx: Lexeme
    sense: Sense
    sense_id: str
    rng: random.Random

    def distractors(self, n: int = 3, hard: int | None = None) -> list[str]:
        """誤答の語義。覚えたての語は見分けやすい語から、記憶の持ちが延びたらつづりの似た語を増やす。"""
        if hard is None:
            days = self.card["stability"] or 0
            hard = 0 if days < srs.OPEN_RECALL_STABILITY else 1 if days < srs.MATURE_DAYS else 2
        return pick_distractors(self.content, self.lx, self.sense, self.rng, self.confusers(), n, hard)

    def confusers(self) -> list[str]:
        """このカードで過去に選んでしまった誤答の語義（優先して選択肢に混ぜる）。"""
        out = []
        for r in self.conn.execute(
            "SELECT payload FROM attempts WHERE kind='vocab' AND card_id LIKE ? AND correct=0 ORDER BY id DESC LIMIT 5",
            (self.sense_id + "|%",),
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
    senses = [c.sense_id, *c.distractors()]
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
        ds = c.distractors(n=1)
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
    # 日本語から英語を選ぶのは易しいので、つづりの似た語を必ず混ぜる
    ds = c.distractors(hard=2)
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
    for sid in c.distractors(n=8, hard=0):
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


def _last_answer(conn: sqlite3.Connection, where: str, args: tuple) -> tuple[str | None, bool]:
    """直前の解答の (出題形式, 正解したか)。"""
    r = conn.execute(
        f"SELECT payload, facet, correct FROM attempts WHERE {where} AND mode NOT IN ('intro','intro_known') ORDER BY id DESC LIMIT 1",
        args,
    ).fetchone()
    return (formats.format_of(json.loads(r["payload"]), r["facet"]), bool(r["correct"])) if r else (None, True)


def _build_review(
    conn: sqlite3.Connection,
    content: Content,
    card: Any,
    now: datetime,
    rng: random.Random,
    audio: bool = False,
    enabled: set[str] | None = None,
) -> dict[str, Any]:
    sense_id, state, stability = card["ref"], card["state"], card["stability"]
    enabled = set(formats.FORMATS) if enabled is None else enabled
    lx, sense = content.senses[sense_id]
    mode = "new" if state is None else "review" if state == 2 else "learn"
    settled = state == 2 and (stability or 0) >= 7
    available = formats.material(content, sense_id) | ({"audio"} if audio else set())
    last, last_ok = _last_answer(conn, "kind='vocab' AND card_id LIKE ?", (sense_id + "|%",))
    avoid = (last, _last_answer(conn, "kind='vocab'", ())[0])
    order: list[str] = []
    if mode == "new" and "meaning" in enabled:
        order = ["meaning"]
    elif not last_ok and last in enabled and set(formats.FORMATS[last].needs) <= available:
        order = [last]  # 間違えた形式で、正解できるまで確かめる
    facets = [f for f in srs.open_facets(state, stability) if f in formats.active_facets(enabled)]
    if "use" in facets and not formats.use_available(content, sense_id, enabled):
        facets.remove("use")
    for facet in formats.choose_facets(facets, rng):
        order += formats.choose_formats(facet, available, settled, rng, avoid, enabled=enabled)
    ctx = Ctx(conn, content, card, lx, sense, sense_id, rng)
    built, fmt = None, "meaning"
    for fmt in [*order, "meaning"]:
        built = BUILDERS[fmt](ctx)
        if built:
            break
    assert built is not None  # 最後の「意味を選ぶ」は必ず作れる
    public, pending = built
    facet = formats.FORMATS[fmt].facet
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
    if p["type"] == "mcq":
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
    fb["auto_next"] = bool(row["correct"] and settings["vocab_auto_next"])
    return fb
