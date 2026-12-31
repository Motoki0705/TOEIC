from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from toeic import autostart, config, store
from toeic.content.loader import load_content

WORDS = [
    ("invoice", "noun", "請求書"),
    ("receipt", "noun", "領収書"),
    ("warehouse", "noun", "倉庫"),
    ("merchandise", "noun", "商品"),
    ("refund", "noun", "払い戻し"),
    ("deadline", "noun", "締め切り"),
    ("budget", "noun", "予算"),
    ("venue", "noun", "会場"),
    ("submit", "verb", "提出する"),
    ("postpone", "verb", "延期する"),
    ("renovate", "verb", "改装する"),
    ("reimburse", "verb", "払い戻す"),
    ("attend", "verb", "出席する"),
    ("hire", "verb", "雇う"),
]

KCS = {
    "categories": [{"id": "pos", "name": "品詞"}, {"id": "verb", "name": "動詞の形"}],
    "kcs": [
        {"id": "g.pos.adj_slot", "name": "形容詞", "category": "pos", "weight": 0.06, "summary": "名詞の前は形容詞"},
        {"id": "g.pos.adv_slot", "name": "副詞", "category": "pos", "weight": 0.08, "summary": "動詞を修飾",
         "prerequisites": ["g.pos.adj_slot"]},
        {"id": "g.verb.voice", "name": "態", "category": "verb", "weight": 0.05, "summary": "目的語の有無"},
    ],
}

PROV = {"generator": "test", "batch": "t", "created_at": "2026-01-01", "verified_by": "test"}


def grammar_item(stem: str, choices: list[str], answer: int, kc: str, **kw) -> dict:
    return {
        "type": "part5_grammar", "stem": stem, "choices": choices, "answer": answer, "kcs": [kc],
        "explanation_ja": "解説", "provenance": PROV, "status": "approved", **kw,
    }


ITEMS = {
    "g.pos.adj_slot": [
        grammar_item("The hotel offers a ------- view of the harbor from every room.", ["beautiful", "beautifully", "beauty", "beautify"], 0, "g.pos.adj_slot"),
        grammar_item("Ms. Tanaka gave a ------- presentation at the annual meeting.", ["success", "successful", "successfully", "succeed"], 1, "g.pos.adj_slot"),
        grammar_item("Our staff remain ------- to helping customers with any request.", ["commit", "commitment", "committed", "committing"], 2, "g.pos.adj_slot"),
    ],
    "g.pos.adv_slot": [
        grammar_item("The new software has been ------- installed on all office computers.", ["success", "successful", "successfully", "succeed"], 2, "g.pos.adv_slot",
                     distractor_kcs={"1": "g.pos.adj_slot"}),
        grammar_item("Sales increased ------- after the advertising campaign was launched.", ["dramatic", "dramatically", "drama", "dramatize"], 1, "g.pos.adv_slot"),
    ],
    "g.verb.voice": [
        grammar_item("The conference room ------- by the facilities team every Friday.", ["cleans", "is cleaned", "cleaning", "has cleaned"], 1, "g.verb.voice"),
    ],
}

NOW = datetime(2026, 3, 2, 1, 0, tzinfo=UTC)  # 10:00 JST


def _lq(skill: str, **kw) -> dict:
    return {"skill": skill, "explanation_ja": "解説", "difficulty_prior": kw.pop("difficulty_prior", 0.0), **kw}


LISTEN_SETS = [
    {"type": "lc_short", "speakers": {"A": {"accent": "us", "gender": "female"}},
     "lines": [{"speaker": "A", "text": "The printer on the third floor is out of paper again."}],
     "questions": [_lq("l.short.meaning", choices=["紙が切れている", "故障している", "新しく届いた", "運んでほしい"], answer=0, difficulty_prior=-1.5)],
     "translation_ja": "3階のプリンターの紙がまた切れています。"},
    {"type": "lc_dictation", "speakers": {"A": {"accent": "ca", "gender": "male"}},
     "lines": [{"speaker": "A", "text": "The shuttle to the airport leaves at 8:45 every morning.",
                "say": "The shuttle to the airport leaves at eight forty-five every morning."}],
     "questions": [_lq("l.short.numbers", blank="The shuttle to the airport leaves at ------- every morning.",
                       answer_text="8:45", accept=["eight forty-five"])],
     "translation_ja": "空港行きのシャトルは毎朝 8 時 45 分に出ます。"},
    {"type": "part2", "speakers": {"Q": {"accent": "uk", "gender": "female"}, "R": {"accent": "us", "gender": "male"}},
     "lines": [{"speaker": "Q", "text": "When will the new printer be delivered?"}], "responder": "R",
     "questions": [_lq("l.p2.wh", choices=["By Thursday at the latest.", "Yes, it prints in color.", "On the second floor."], answer=0)],
     "translation_ja": "Q: 新しいプリンターはいつ届きますか。 R: 遅くとも木曜日までには。"},
    {"type": "part3", "speakers": {"W": {"accent": "au", "gender": "female"}, "M": {"accent": "us", "gender": "male"}},
     "lines": [
         {"speaker": "W", "text": "Hi, this is Dana at Kessler Logistics. Our conference room projector stopped working."},
         {"speaker": "M", "text": "I'm sorry to hear that. Is the power light on?"},
         {"speaker": "W", "text": "It is, but nothing shows up on the screen."},
         {"speaker": "M", "text": "Then I'll stop by this afternoon and bring a replacement cable."},
     ],
     "questions": [
         _lq("l.p3.gist", question="Why is the woman calling?", question_ja="女性はなぜ電話していますか。",
             choices=["To report a broken device", "To book a room", "To order supplies", "To cancel a delivery"], answer=0),
         _lq("l.p3.detail", question="What is the problem?", choices=["No image appears", "No power", "A missing remote", "A loud noise"], answer=0),
         _lq("l.p3.next", question="What will the man do?", choices=["Visit this afternoon", "Send a manual", "Call back tomorrow", "Order a projector"], answer=0),
     ],
     "translation_ja": "W: … M: …"},
]

# 聞く教材（長文・言い回し）
PASSAGES = [
    {"id": f"lost-key-{n}", "kind": "story", "series": "The Lost Key", "series_ja": "消えた鍵", "episode": n,
     "title": f"Part {n}", "title_ja": f"その{n}", "blurb_ja": "鍵がない。",
     "speakers": {"Mia": {"accent": "us", "gender": "female"}, "Tom": {"accent": "uk", "gender": "male"}},
     "lines": [
         {"speaker": "Mia", "text": "The key was here at 9:15.", "say": "The key was here at nine fifteen.", "ja": "鍵は9時15分にはここにあった。"},
         {"speaker": "Tom", "text": f"Did you check room {'one' if n == 1 else 'two'}?", "ja": "部屋は見た？"},
         {"speaker": "Tom", "text": "It is always open.", "ja": "いつも開いてる。"},
         {"speaker": "Mia", "text": "Not today, it isn't.", "ja": "今日は閉まってる。"},
         {"speaker": "Tom", "text": "Then someone has the key.", "ja": "じゃあ誰かが持ってる。"},
     ]}
    for n in (1, 2)
]
PHRASES = [
    {"scene": "trouble", "phrase": "be out of ~", "phrase_say": "be out of something", "ja": "〜を切らしている", "note_ja": "out of は「アウタ」とつながる。",
     "examples": [{"text": "We're out of paper again.", "hit": "out of", "ja": "また紙が切れています。"},
                  {"text": "The shop was out of milk.", "hit": "was out of", "ja": "店に牛乳がなかった。"}]},
    {"scene": "request", "phrase": "Could you give me a hand?", "ja": "手伝ってもらえますか",
     "examples": [{"text": "Could you give me a hand with these boxes?", "hit": "give me a hand", "ja": "この箱を手伝ってもらえますか。"}]},
]

# 補強済みの語（例文と派生語がある → 例文・派生語を使う出題形式が使える）
ENRICH = [
    {
        "id": "w.attend", "pos": "verb",
        "senses": [{"id": "w.attend.1", "ja": "出席する", "example": "All staff are required to attend the training session.",
                    "example_ja": "全社員が研修に出席する必要がある。"}],
        "family": [{"lemma": "attendance", "pos": "noun"}, {"lemma": "attendee", "pos": "noun"}, {"lemma": "attentive", "pos": "adj"}],
        "collocations": ["attend a meeting"],
    },
    {
        "id": "w.submit", "pos": "verb",
        "senses": [{"id": "w.submit.1", "ja": "提出する", "example": "Please submit the form by Friday.",
                    "example_ja": "金曜日までに用紙を提出してください。"}],
        "family": [{"lemma": "submission", "pos": "noun"}],
    },
]


@pytest.fixture
def content_dir(tmp_path: Path) -> Path:
    root = tmp_path / "content"
    (root / "lexicon").mkdir(parents=True)
    with (root / "lexicon" / "tsl.jsonl").open("w", encoding="utf-8") as f:
        for i, (lemma, pos, ja) in enumerate(WORDS, start=1):
            f.write(json.dumps({
                "id": f"w.{lemma}", "lemma": lemma, "pos": pos,
                "senses": [{"id": f"w.{lemma}.1", "ja": ja}],
                "forms": [lemma + "s"], "decks": {"tsl": i},
            }, ensure_ascii=False) + "\n")
    (root / "grammar").mkdir()
    (root / "grammar" / "kc_graph.yaml").write_text(yaml.safe_dump(KCS, allow_unicode=True), encoding="utf-8")
    (root / "items" / "grammar").mkdir(parents=True)
    for kc, items in ITEMS.items():
        with (root / "items" / "grammar" / f"{kc}.jsonl").open("w", encoding="utf-8") as f:
            for it in items:
                f.write(json.dumps(it, ensure_ascii=False) + "\n")
    ldir = root / "listening"
    (ldir / "sets").mkdir(parents=True)
    for name in ("skills.yaml", "voices.yaml"):
        (ldir / name).write_text((config.ROOT / "content" / "listening" / name).read_text(encoding="utf-8"), encoding="utf-8")
    from toeic.models import ListeningSet

    with (ldir / "sets" / "test.jsonl").open("w", encoding="utf-8") as f:
        for row in LISTEN_SETS:
            ls = ListeningSet.model_validate({**row, "provenance": PROV, "status": "approved"})
            f.write(json.dumps({**row, "id": ls.content_id(), "provenance": PROV, "status": "approved"}, ensure_ascii=False) + "\n")
    from toeic.models import Phrase

    (ldir / "passages").mkdir()
    with (ldir / "passages" / "test.jsonl").open("w", encoding="utf-8") as f:
        for row in PASSAGES:
            f.write(json.dumps({**row, "provenance": PROV}, ensure_ascii=False) + "\n")
    with (ldir / "phrases.jsonl").open("w", encoding="utf-8") as f:
        for row in PHRASES:
            pid = Phrase.model_validate({**row, "provenance": PROV}).content_id()
            f.write(json.dumps({**row, "id": pid, "provenance": PROV}, ensure_ascii=False) + "\n")
    (root / "lexicon" / "enrich").mkdir()
    with (root / "lexicon" / "enrich" / "test.jsonl").open("w", encoding="utf-8") as f:
        for row in ENRICH:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return root


@pytest.fixture(autouse=True)
def _isolate_user_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """テストが本物の var/（自分の本・自分で足す語）を読まないようにする。"""
    monkeypatch.setattr(config, "VAR_DIR", tmp_path / "var")


class FakeAutostart:
    """OS の登録（Windows のレジストリ・~/.config/autostart など）の代わり。テストから本物を触らないようにする。"""

    where = "テスト用"

    def __init__(self) -> None:
        self.value: str | None = None
        self.off = False
        self.unsupported = ""
        self.fail = False

    def reason(self) -> str:
        return self.unsupported

    def expected(self, host: str, port: int) -> str:
        return f"serve {host}:{port}"

    def command(self, host: str, port: int) -> str:
        return self.expected(host, port)

    def read(self) -> tuple[str | None, bool]:
        return self.value, self.off

    def write(self, value: str) -> None:
        if self.fail:
            raise OSError("書き込めません")
        self.value, self.off = value, False

    def delete(self) -> None:
        self.value = None


@pytest.fixture(autouse=True)
def fake_autostart(monkeypatch: pytest.MonkeyPatch) -> FakeAutostart:
    fake = FakeAutostart()
    monkeypatch.setattr(autostart, "_backend", lambda: fake)
    return fake


@pytest.fixture
def content(content_dir: Path):
    c = load_content(content_dir)
    assert not c.errors, c.errors
    return c


@pytest.fixture
def conn(tmp_path: Path):
    c = store.connect(tmp_path / "test.db")
    store.save_settings(c, {"vocab_decks": ["tsl"]})
    yield c
    c.close()
