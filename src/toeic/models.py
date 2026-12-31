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
        # g.: 文法（content/grammar/kc_graph.yaml）、l.: リスニング（content/listening/skills.yaml）
        if not re.fullmatch(r"[gl]\.[a-z0-9_]+\.[a-z0-9_]+", v):
            raise ValueError(f"KC id は g.<category>.<name>（リスニングは l.<category>.<name>）形式にしてください: {v!r}")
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


# --------------------------------------------------------------------------- リスニング

ListeningType = Literal["lc_short", "lc_dictation", "part2", "part3", "part4"]
Accent = Literal["us", "uk", "ca", "au"]
Gender = Literal["female", "male"]

ACCENT_JA: dict[str, str] = {"us": "米", "uk": "英", "ca": "加", "au": "豪"}
LISTENING_TYPE_JA: dict[str, str] = {
    "lc_short": "短い文",
    "lc_dictation": "書き取り",
    "part2": "応答問題（Part 2）",
    "part3": "会話（Part 3）",
    "part4": "説明文（Part 4）",
}
# 種類ごとの話し手の数・発話の数・設問の数・選択肢の数
_LC_RULES: dict[str, dict[str, tuple[int, int] | int]] = {
    "lc_short": {"speakers": (1, 1), "lines": (1, 1), "questions": (1, 1), "choices": 4},
    "lc_dictation": {"speakers": (1, 1), "lines": (1, 1), "questions": (1, 1), "choices": 0},
    "part2": {"speakers": (2, 2), "lines": (1, 1), "questions": (1, 1), "choices": 3},
    "part3": {"speakers": (2, 3), "lines": (4, 14), "questions": (3, 3), "choices": 4},
    "part4": {"speakers": (1, 1), "lines": (2, 10), "questions": (3, 3), "choices": 4},
}


class Speaker(Strict):
    accent: Accent
    gender: Gender
    role: str | None = None  # 例: "receptionist"（作成役のメモ。音声には使わない）


class Line(Strict):
    """1 つの発話（音声は発話ごとに作る）。"""

    speaker: str
    text: str = Field(min_length=1)  # 表示用の英文
    say: str | None = None  # 読み上げ用（数字・記号を語で書いたもの）。無ければ text を読む

    @property
    def spoken(self) -> str:
        return self.say or self.text


class ListeningQuestion(Strict):
    skill: str  # リスニングの KC（l.*）
    question: str | None = None  # 英語の設問（Part 3・4）
    question_ja: str | None = None
    choices: list[str] = []  # lc_short は日本語 4 つ、Part 2 は話される応答 3 つ、Part 3・4 は英語 4 つ
    choices_say: list[str] = []  # Part 2 の応答の読み上げ用（数字などを語で書いたもの）。無ければ choices を読む
    answer: int | None = None
    blank: str | None = None  # 書き取り: 発話の一部を ------- にした文
    answer_text: str | None = None  # 書き取り: 空欄に入る語句
    accept: list[str] = []  # 書き取り: 正解として認める別の書き方（数字・語など）
    explanation_ja: str = Field(min_length=1)
    difficulty_prior: float = Field(default=0.0, ge=-3, le=3)


class ListeningSet(Strict):
    """1 つの音声（発話の並び）と、それについての設問。"""

    id: str | None = None
    type: ListeningType
    speakers: dict[str, Speaker]
    lines: list[Line] = Field(min_length=1)
    responder: str | None = None  # Part 2: 応答（選択肢）を読む話し手
    questions: list[ListeningQuestion] = Field(min_length=1)
    translation_ja: str = Field(min_length=1)  # 音声全体の和訳（Part 2 は質問と正解の応答）
    provenance: Provenance
    status: ItemStatus = "draft"

    @model_validator(mode="after")
    def _check(self) -> ListeningSet:
        rule = _LC_RULES[self.type]
        lo, hi = rule["speakers"]  # type: ignore[misc]
        if not lo <= len(self.speakers) <= hi:
            raise ValueError(f"{self.type} の話し手は {lo}〜{hi} 人です（{len(self.speakers)} 人）")
        lo, hi = rule["lines"]  # type: ignore[misc]
        if not lo <= len(self.lines) <= hi:
            raise ValueError(f"{self.type} の発話は {lo}〜{hi} 個です（{len(self.lines)} 個）")
        lo, hi = rule["questions"]  # type: ignore[misc]
        if not lo <= len(self.questions) <= hi:
            raise ValueError(f"{self.type} の設問は {lo}〜{hi} 問です（{len(self.questions)} 問）")
        for ln in self.lines:
            if ln.speaker not in self.speakers:
                raise ValueError(f"発話の話し手 {ln.speaker!r} が speakers にありません")
        if self.type == "part3" and len({ln.speaker for ln in self.lines}) != len(self.speakers):
            raise ValueError("part3 は全員が少なくとも 1 回話してください")
        if self.type == "part2":
            if self.responder not in self.speakers or self.responder == self.lines[0].speaker:
                raise ValueError("part2 は responder に、質問した人とは別の話し手を指定してください")
        elif self.responder is not None:
            raise ValueError("responder は part2 だけで使います")
        n_choices = rule["choices"]
        for i, q in enumerate(self.questions, start=1):
            where = f"設問 {i}"
            if not q.skill.startswith("l."):
                raise ValueError(f"{where}: skill はリスニングの KC（l.*）にしてください: {q.skill}")
            if self.type == "lc_dictation":
                if q.choices or q.answer is not None:
                    raise ValueError(f"{where}: 書き取りには choices・answer を付けません")
                if not q.blank or q.blank.count(BLANK) != 1 or not q.answer_text:
                    raise ValueError(f"{where}: 書き取りには blank（{BLANK!r} を 1 つ）と answer_text が必要です")
                filled = q.blank.replace(BLANK, q.answer_text)
                if _norm_words(filled) != _norm_words(self.lines[0].text):
                    raise ValueError(f"{where}: blank に answer_text を入れた文が発話と一致しません")
                continue
            if q.blank or q.answer_text or q.accept:
                raise ValueError(f"{where}: blank・answer_text・accept は書き取りだけで使います")
            if len(q.choices) != n_choices:
                raise ValueError(f"{where}: 選択肢は {n_choices} つにしてください")
            norm = [c.strip().lower() for c in q.choices]
            if any(not c for c in norm) or len(set(norm)) != len(norm):
                raise ValueError(f"{where}: 空の選択肢・重複した選択肢があります")
            if q.answer is None or not 0 <= q.answer < n_choices:
                raise ValueError(f"{where}: answer は 0〜{n_choices - 1} にしてください")
            if q.choices_say and (self.type != "part2" or len(q.choices_say) != len(q.choices)):
                raise ValueError(f"{where}: choices_say は part2 で、choices と同じ数だけ書きます")
            if self.type in ("part3", "part4") and not q.question:
                raise ValueError(f"{where}: {self.type} には英語の設問（question）が必要です")
        return self

    def content_id(self) -> str:
        return listening_id_for(self.type, [ln.text for ln in self.lines])

    def question_id(self, index: int) -> str:
        """設問ごとの id（解答ログの item_id・難易度 b の単位）。"""
        return f"{self.id or self.content_id()}#{index + 1}"


def _norm_words(s: str) -> list[str]:
    return normalize_stem(s).split()


def listening_id_for(set_type: str, texts: list[str]) -> str:
    digest = hashlib.sha1((set_type + "|" + " / ".join(normalize_stem(t) for t in texts)).encode()).hexdigest()[:10]
    return f"l-{digest}"


def split_question_id(item_id: str) -> tuple[str, int] | None:
    """"l-xxxx#2" → ("l-xxxx", 1)。リスニングの設問 id でなければ None。"""
    m = re.fullmatch(r"(l-[0-9a-f]{10})#(\d+)", item_id or "")
    return (m.group(1), int(m.group(2)) - 1) if m else None


# --------------------------------------------------------------------------- 聞く教材（長文・言い回し。採点しない）

PassageKind = Literal["story", "talk"]
PASSAGE_KIND_JA: dict[str, str] = {"story": "短い話", "talk": "ラジオ"}
Scene = Literal["request", "suggest", "schedule", "phone", "meeting", "shopping", "travel", "trouble", "work", "reply"]
SCENE_JA: dict[str, str] = {
    "request": "依頼・許可",
    "suggest": "提案・誘い",
    "schedule": "予定・変更",
    "phone": "電話・伝言",
    "meeting": "会議・連絡",
    "shopping": "買い物・注文",
    "travel": "交通・旅行",
    "trouble": "故障・トラブル",
    "work": "人事・仕事の分担",
    "reply": "遠回しな応答",
}


class PassageLine(Line):
    """長文の 1 行（1〜2 文）。音声・和訳・くり返しの単位。"""

    ja: str = Field(min_length=1)


class Passage(Strict):
    """通して聞く長文（連続ドラマ・短い話・ラジオ）。"""

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{2,60}$")
    kind: PassageKind
    series: str | None = None  # 連続もののシリーズ名（同じシリーズの同じ登場人物は、いつも同じ声になる）
    series_ja: str | None = None
    episode: int | None = Field(default=None, ge=1)
    title: str = Field(min_length=1)
    title_ja: str = Field(min_length=1)
    blurb_ja: str = Field(min_length=1)  # 一覧に出す紹介（結末は書かない）
    speakers: dict[str, Speaker] = Field(min_length=1)
    lines: list[PassageLine] = Field(min_length=5)
    provenance: Provenance
    status: ItemStatus = "approved"

    @model_validator(mode="after")
    def _check(self) -> Passage:
        unknown = {ln.speaker for ln in self.lines} - set(self.speakers)
        if unknown:
            raise ValueError(f"speakers に無い話し手: {sorted(unknown)}")
        kinds = [(sp.accent, sp.gender) for sp in self.speakers.values()]
        if len(set(kinds)) != len(kinds):
            raise ValueError("訛りと性別の両方が同じ話し手がいます（声で聞き分けられません）")
        if bool(self.series) != bool(self.episode) or bool(self.series) != bool(self.series_ja):
            raise ValueError("連続ものには series・series_ja・episode をすべて書きます")
        return self


class PhraseExample(Strict):
    text: str = Field(min_length=1)
    say: str | None = None
    hit: str = Field(min_length=1)  # text の中の、言い回しに当たる部分
    ja: str = Field(min_length=1)

    @property
    def spoken(self) -> str:
        return self.say or self.text


class Phrase(Strict):
    """くり返し聞く言い回し。音声は「言い回し → 例文 1 → 例文 2」。"""

    id: str | None = None
    scene: Scene
    phrase: str = Field(min_length=1)
    phrase_say: str | None = None  # 「~」のところに短い語を入れた読み上げ用
    ja: str = Field(min_length=1)
    note_ja: str | None = None
    examples: list[PhraseExample] = Field(min_length=1, max_length=3)
    provenance: Provenance
    status: ItemStatus = "approved"

    @model_validator(mode="after")
    def _check(self) -> Phrase:
        if "~" in self.phrase and not self.phrase_say:
            raise ValueError("「~」を含む言い回しには phrase_say が必要です")
        for ex in self.examples:
            if ex.hit not in ex.text:
                raise ValueError(f"hit {ex.hit!r} が例文 {ex.text!r} にありません")
        return self

    def content_id(self) -> str:
        return "ph-" + hashlib.sha1(normalize_stem(self.phrase).encode()).hexdigest()[:10]
