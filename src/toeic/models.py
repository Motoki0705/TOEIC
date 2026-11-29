"""教材のスキーマ（Pydantic）。

教材（content/ 以下のファイル）はすべてここで定義したモデルで読み込み・検証する。
サブエージェントが書いた問題もこのスキーマを通らないと問題バンクに入らない。
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Pos = Literal["noun", "verb", "adj", "adv", "prep", "conj", "pron", "det", "phrase", "other"]

POS_JA: dict[str, str] = {
    "noun": "名",
    "verb": "動",
    "adj": "形",
    "adv": "副",
    "prep": "前",
    "conj": "接",
    "pron": "代",
    "det": "限",
    "phrase": "句",
    "other": "他",
}

BLANK = "-------"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- 語彙


class Sense(Strict):
    id: str
    ja: str = Field(min_length=1)
    en: str | None = None
    example: str | None = None
    example_ja: str | None = None


class FamilyMember(Strict):
    lemma: str
    pos: Pos


class Lexeme(Strict):
    """見出し語。複数のデッキ（TSL・書籍など）に属しうる。"""

    id: str
    lemma: str
    pos: Pos
    senses: list[Sense] = Field(min_length=1)
    forms: list[str] = []
    family: list[FamilyMember] = []
    collocations: list[str] = []
    # デッキ名 → デッキ内の順位（頻度順位や書籍の番号）
    decks: dict[str, int | None] = {}
    level: str | None = None
    ref_ja: str | None = None  # 参考：英和辞書の原文（EJDict, CC0）
    enriched: bool = False
    tags: list[str] = []

    @field_validator("id")
    @classmethod
    def _id_format(cls, v: str) -> str:
        if not re.fullmatch(r"w\.[^\s.A-Z]+", v):
            raise ValueError(f"lexeme id は w.<lemma> 形式にしてください: {v!r}")
        return v


def lexeme_id(lemma: str) -> str:
    return "w." + re.sub(r"\s+", "_", lemma.strip().lower()).replace(".", "")


class LexemeOverlay(Strict):
    """サブエージェントによる語彙の補強（content/lexicon/enrich/*.jsonl）。"""

    id: str
    pos: Pos | None = None
    senses: list[Sense] | None = None
    family: list[FamilyMember] | None = None
    collocations: list[str] | None = None
    note: str | None = None


# --------------------------------------------------------------------------- 文法


class KC(Strict):
    """Knowledge Component：1 つの判断ルール。"""

    id: str
    name: str
    category: str
    summary: str
    tips: list[str] = []
    parts: list[int] = [5]
    weight: float = Field(gt=0)
    prerequisites: list[str] = []

    @field_validator("id")
    @classmethod
    def _id_format(cls, v: str) -> str:
        if not re.fullmatch(r"g\.[a-z_]+\.[a-z0-9_]+", v):
            raise ValueError(f"KC id は g.<category>.<name> 形式にしてください: {v!r}")
        return v


class KCCategory(Strict):
    id: str
    name: str


class KCGraph(Strict):
    categories: list[KCCategory]
    kcs: list[KC]


# --------------------------------------------------------------------------- 問題

ItemType = Literal["part5_grammar", "part5_vocab", "vocab_cloze"]
ItemStatus = Literal["draft", "approved", "flagged", "retired"]


class Provenance(Strict):
    generator: str  # 例: "subagent:toeic-item-writer"
    batch: str
    created_at: date
    verified_by: str | None = None


class Item(Strict):
    """4 択問題。Part 5 形式の文法・語彙問題と、単語の例文穴埋めを同じ形で扱う。"""

    id: str | None = None
    type: ItemType
    stem: str
    choices: list[str] = Field(min_length=4, max_length=4)
    answer: int = Field(ge=0, le=3)
    kcs: list[str] = []
    senses: list[str] = []
    # 誤答の選択肢番号（文字列）→ その誤答を選ぶ人が誤解している KC
    distractor_kcs: dict[str, str] = {}
    explanation_ja: str = Field(min_length=1)
    translation_ja: str | None = None
    difficulty_prior: float = Field(default=0.0, ge=-3, le=3)
    provenance: Provenance
    status: ItemStatus = "draft"

    @field_validator("choices")
    @classmethod
    def _unique_choices(cls, v: list[str]) -> list[str]:
        norm = [c.strip().lower() for c in v]
        if any(not c for c in norm):
            raise ValueError("空の選択肢があります")
        if len(set(norm)) != len(norm):
            raise ValueError(f"選択肢が重複しています: {v}")
        return v

    @model_validator(mode="after")
    def _check(self) -> Item:
        if self.stem.count(BLANK) != 1:
            raise ValueError(f"stem には空欄 {BLANK!r} をちょうど 1 つ入れてください")
        if not self.kcs and not self.senses:
            raise ValueError("kcs か senses の少なくとも一方が必要です")
        if self.type == "part5_grammar" and not self.kcs:
            raise ValueError("part5_grammar には kcs が必要です")
        if self.type in ("vocab_cloze", "part5_vocab") and not self.senses:
            raise ValueError(f"{self.type} には senses が必要です")
        for k in self.distractor_kcs:
            if k not in {"0", "1", "2", "3"} or int(k) == self.answer:
                raise ValueError(f"distractor_kcs のキーは正解以外の選択肢番号にしてください: {k}")
        return self

    def content_id(self) -> str:
        return item_id_for(self.type, self.stem)


def normalize_stem(stem: str) -> str:
    s = unicodedata.normalize("NFKC", stem).lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def item_id_for(item_type: str, stem: str) -> str:
    prefix = {"part5_grammar": "g", "part5_vocab": "v", "vocab_cloze": "c"}[item_type]
    digest = hashlib.sha1(normalize_stem(stem).encode()).hexdigest()[:10]
    return f"{prefix}-{digest}"
