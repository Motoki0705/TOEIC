"""単語の出題形式。

形式は 3 つの段階に分かれる:

- recognize（意味がわかる）: 意味を選ぶ / ○× / 聞いて意味を選ぶ / 例文の中の意味
- recall（英語が出てくる）: 英語を選ぶ / 文字の並べ替え / スペルを書く / 聞いて書く
- use（文の中で使える）: 例文の穴埋め（選択・入力）/ 派生語を選ぶ / 作成済みの例文問題

学習の単位（FSRS のカード）は語義に 1 枚。同じカードを毎回ちがう形式で出し、記憶の持ちが延びたら上の段階の
形式も混ぜる。使う形式は設定で選べる。採点の時間の基準は形式ごとに持つ。
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass

from fsrs import Rating

from toeic.content.loader import Content
from toeic.models import Lexeme, Sense


@dataclass(frozen=True)
class Format:
    id: str
    facet: str
    name: str
    fast_ms: int  # これより速い正解は Easy
    slow_ms: int  # これより遅い正解は Hard
    needs: tuple[str, ...] = ()  # example | family | items | audio
    max_rating: Rating = Rating.Good  # 選ぶ形式は勘でも当たるので、速くても Good まで（入力する形式は Easy まで）
    weight_new: float = 1.0  # 覚えたて（学習中・安定度 7 日未満）での出やすさ
    weight_old: float = 1.0  # 定着してきてからの出やすさ
    # 入力する形式: BASE_LETTERS を超える 1 文字ごとに、速い・遅いの基準を延ばす（ミリ秒）
    fast_per_letter: int = 0
    slow_per_letter: int = 0
    choice: bool = True  # 選択肢から選ぶ形式（False は文字を入力・並べ替える形式）

    def thresholds(self, letters: int | None = None) -> tuple[int, int]:
        """(これより速い正解は Easy, これより遅い正解は Hard) のミリ秒。letters は答えの文字数。"""
        extra = max(0, (letters or 0) - BASE_LETTERS)
        return self.fast_ms + self.fast_per_letter * extra, self.slow_ms + self.slow_per_letter * extra


# 入力する形式の時間の基準（fast_ms / slow_ms）は、この文字数の語を想定している
BASE_LETTERS = 5


def letters(text: str | None) -> int:
    """答えの文字数（空白・記号は数えない）。"""
    return sum(ch.isalpha() for ch in text or "")


FORMATS: dict[str, Format] = {
    f.id: f
    for f in [
        Format("meaning", "recognize", "意味を選ぶ", 2500, 8000, weight_new=3, weight_old=1),
        Format("judge", "recognize", "○×で答える", 1500, 5000, weight_new=1.5, weight_old=0.5),
        Format("listen", "recognize", "聞いて意味を選ぶ", 3500, 10000, ("audio",), weight_new=1, weight_old=2),
        Format("context", "recognize", "例文の中の意味", 5000, 15000, ("example",), weight_new=1, weight_old=2),
        Format("pick_en", "recall", "英語を選ぶ", 3000, 9000, weight_new=3, weight_old=0.5),
        Format("scramble", "recall", "文字の並べ替え", 6000, 20000, weight_new=2, weight_old=1, fast_per_letter=600, slow_per_letter=2000, choice=False, max_rating=Rating.Easy),
        Format("spell", "recall", "スペルを書く", 4000, 15000, weight_new=1, weight_old=3, fast_per_letter=400, slow_per_letter=1500, choice=False, max_rating=Rating.Easy),
        Format("dictation", "recall", "聞いて書く", 6000, 20000, ("audio",), weight_new=0.5, weight_old=2, fast_per_letter=600, slow_per_letter=2000, choice=False, max_rating=Rating.Easy),
        Format("cloze", "use", "例文の穴埋め（選択）", 6000, 20000, ("example",), weight_new=3, weight_old=1),
        Format("cloze_type", "use", "例文の穴埋め（入力）", 8000, 25000, ("example",), weight_new=1, weight_old=2.5, fast_per_letter=600, slow_per_letter=2000, choice=False, max_rating=Rating.Easy),
        Format("family", "use", "派生語を選ぶ", 6000, 20000, ("family",), weight_new=1.5, weight_old=1.5),
        Format("item", "use", "例文問題", 6000, 25000, ("items",), weight_new=2, weight_old=2),
    ]
}

# 形式を記録していなかった頃の解答の形式
DEFAULT_FORMAT = {"recognize": "meaning", "recall": "spell", "use": "item"}
# どの形式も作れなかったときの最後の手段（教材がなくても必ず作れる）
FALLBACK = {"recognize": "meaning", "recall": "spell", "use": "spell"}
# 設定で「スペルを書く」を外しているとき
FALLBACK_NO_SPELL = {"recognize": "meaning", "recall": "pick_en", "use": "pick_en"}

# 上の段階の形式も出せるようになった語で、どの段階から出すかの重み
FACET_WEIGHT = {"recognize": 2.0, "recall": 1.0, "use": 1.0}

FACET_FORMATS: dict[str, list[str]] = {}
for _f in FORMATS.values():
    FACET_FORMATS.setdefault(_f.facet, []).append(_f.id)


def enabled_formats(settings: dict) -> set[str]:
    """設定で選んだ出題形式。「意味」の段階は最初に必要なので、1 つも無ければ「意味を選ぶ」を足す。"""
    value = settings["vocab_formats"]
    if isinstance(value, str):  # 形式を 1 つずつ選べるようになる前の設定（all / choice）
        value = [f.id for f in FORMATS.values() if f.choice or value != "choice"]
    chosen = set(value) & set(FORMATS)
    return chosen if chosen & set(FACET_FORMATS["recognize"]) else chosen | {"meaning"}


def active_facets(enabled: set[str]) -> list[str]:
    """出題する段階（形式を 1 つも選んでいない段階は使わない）。"""
    return [facet for facet, ids in FACET_FORMATS.items() if enabled & set(ids)]


def format_of(payload: dict | None, facet: str | None) -> str:
    fmt = (payload or {}).get("format")
    if fmt in FORMATS:
        return fmt
    return DEFAULT_FORMAT.get(facet or "", "meaning")


def format_name(fmt: str) -> str:
    return FORMATS[fmt].name if fmt in FORMATS else fmt


# --------------------------------------------------------------------------- 教材から作れるか


@dataclass(frozen=True)
class ExampleSpan:
    """例文の中で見出し語が現れる位置。"""

    text: str
    start: int
    end: int
    translation: str | None

    @property
    def surface(self) -> str:
        return self.text[self.start : self.end]

    @property
    def before(self) -> str:
        return self.text[: self.start]

    @property
    def after(self) -> str:
        return self.text[self.end :]


def find_example(lx: Lexeme, sense: Sense) -> ExampleSpan | None:
    """語義の例文から見出し語（または活用形）を探す。見つからなければ例文の形式は使わない。"""
    if not sense.example:
        return None
    candidates = sorted({lx.lemma, *lx.forms}, key=len, reverse=True)
    for c in candidates:
        if not c:
            continue
        m = re.search(r"(?<![A-Za-z])" + re.escape(c) + r"(?![A-Za-z])", sense.example, flags=re.IGNORECASE)
        if m:
            return ExampleSpan(sense.example, m.start(), m.end(), sense.example_ja)
    return None


def family_choices(lx: Lexeme, span: ExampleSpan) -> list[str]:
    """派生語の選択肢（品詞がちがうものだけ。品詞が同じだと文法で正解が決まらない）。"""
    surface = span.surface.lower()
    out: list[str] = []
    for f in lx.family:
        lemma = f.lemma.strip()
        if f.pos == lx.pos or " " in lemma or lemma.lower() == surface or lemma.lower() == lx.lemma.lower():
            continue
        if lemma.lower() not in {o.lower() for o in out}:
            out.append(lemma)
    return out


def material(content: Content, sense_id: str) -> set[str]:
    """この語義で使える教材（example / family / items）。"""
    lx, sense = content.senses[sense_id]
    have: set[str] = set()
    span = find_example(lx, sense)
    if span:
        have.add("example")
        if len(family_choices(lx, span)) >= 2:
            have.add("family")
    if content.items_by_sense.get(sense_id):
        have.add("items")
    return have


def use_available(content: Content, sense_id: str, enabled: set[str]) -> bool:
    """「用法」の段階を出せるか（選んだ形式に要る例文・派生語・例文問題がある）。"""
    if sense_id not in content.senses:
        return False
    have = material(content, sense_id)
    return any(set(FORMATS[f].needs) <= have for f in FACET_FORMATS["use"] if f in enabled)


def choose_facets(facets: list[str], rng: random.Random) -> list[str]:
    """出す段階の候補を、重み付きでランダムな順に並べて返す。"""
    return sorted(facets, key=lambda f: rng.random() ** (1 / FACET_WEIGHT[f]), reverse=True)


def choose_formats(
    facet: str,
    available: set[str],
    settled: bool,
    rng: random.Random,
    avoid: tuple[str | None, ...] = (),
    enabled: set[str] | None = None,
) -> list[str]:
    """出す形式の候補を、重み付きでランダムな順に並べて返す（先頭から作れたものを使う）。enabled は設定で選んだ形式。"""
    enabled = set(FORMATS) if enabled is None else enabled
    cands = []
    for fid in FACET_FORMATS[facet]:
        f = FORMATS[fid]
        if fid not in enabled or not set(f.needs) <= available:
            continue
        w = f.weight_old if settled else f.weight_new
        if avoid and fid == avoid[0]:
            w *= 0.25  # 同じカードで前回と同じ形式は避ける
        elif fid in avoid:
            w *= 0.5  # 直前の問題と同じ形式も少し避ける
        cands.append((fid, w))
    order: list[str] = []
    while cands:
        total = sum(w for _, w in cands)
        x = rng.random() * total
        for i, (fid, w) in enumerate(cands):
            x -= w
            if x <= 0 or i == len(cands) - 1:
                order.append(fid)
                cands.pop(i)
                break
    fb = (FALLBACK if "spell" in enabled else FALLBACK_NO_SPELL)[facet]
    if fb not in order:
        order.append(fb)
    return order
