import json
from pathlib import Path

from toeic.content.loader import load_content
from toeic.content.opendata import build_curated, build_deck, guess_pos, short_gloss, short_terms
from toeic.content.validate import find_cycle, validate_content
from toeic.models import Item

REPO_CONTENT = Path(__file__).resolve().parents[1] / "content"


def test_repository_content_is_valid():
    content = load_content(REPO_CONTENT)
    assert not content.errors, content.errors[:5]
    assert validate_content(content) == []
    assert len(content.kcs) >= 30


def test_fixture_content_is_valid(content):
    assert validate_content(content) == []
    assert len(content.approved_items()) == 6
    assert content.items_by_kc["g.pos.adj_slot"]


def test_item_id_is_derived_from_stem(content):
    for rec in content.items.values():
        assert rec.item.id == rec.item.content_id()


def test_cycle_detection():
    assert find_cycle({"a": ["b"], "b": ["c"], "c": ["a"]})
    assert not find_cycle({"a": ["b"], "b": [], "c": ["a"]})


def test_item_validation_rejects_bad_items():
    import pytest
    from pydantic import ValidationError

    base = {
        "type": "part5_grammar", "stem": "The ------- is here.", "choices": ["a", "b", "c", "d"],
        "answer": 0, "kcs": ["g.pos.adj_slot"], "explanation_ja": "x",
        "provenance": {"generator": "t", "batch": "t", "created_at": "2026-01-01"},
    }
    Item.model_validate(base)
    for bad in (
        {"stem": "No blank here."},
        {"choices": ["a", "a", "c", "d"]},
        {"kcs": []},
        {"distractor_kcs": {"0": "g.pos.adj_slot"}},  # 正解の番号
    ):
        with pytest.raises(ValidationError):
            Item.model_validate({**base, **bad})


def test_short_gloss():
    g = short_gloss("〈C〉『請求書』,送り状 / 〈U〉送ること")
    assert g.startswith("請求書") and "送ること" not in g
    g = short_gloss("(…を)『延期する』,後回しにする《+名》")
    assert g.startswith("延期する")
    assert "(" not in short_gloss("(会議などの)『議題』(agenda)")


def test_gloss_keeps_words_starting_with_particle_kana():
    assert short_gloss("『はしご』") == "はしご"
    assert short_gloss("『のこぎり』") == "のこぎり"
    assert short_gloss("〈金など〉を返済する,払い戻す") == "返済する，払い戻す"
    assert short_gloss("〈人〉に『知らせる』,通報する(inform)").startswith("知らせる")


def test_short_terms():
    assert short_terms("配布，分布，流通") == "配布，分布，流通"
    assert short_terms("適応；オリエンテーション；方向性；新人研修の説明会", max_len=14) == "適応，オリエンテーション"
    assert short_terms("") == ""


def test_curated_word_list(tmp_path):
    tsv = tmp_path / "ai.tsv"
    tsv.write_text(
        "# コメント\nlemma\tpos\tja\tforms\n"
        "robust\tadj\t頑健な\n"
        "invoice\tnoun\t請求書\n"  # ほかのデッキにある語は除く
        "debug\tverb\t不具合を取り除く\tdebugs debugged debugging\n"
        "query\tnoun\t問い合わせ\n"
        "optimize\tverb\t最適化する\n"
        "ground truth\tphrase\t正解データ\t-\n"
        "robust\tadj\t重複\n",
        encoding="utf-8",
    )
    lexemes, skipped = build_curated("ai", tsv, {"robust": "たくましい"}, taken={"invoice"})
    by = {lx.lemma: lx for lx in lexemes}
    assert [lx.lemma for lx in lexemes] == ["robust", "debug", "query", "optimize", "ground truth"]
    assert skipped == ["invoice", "robust"]
    assert [lx.decks["ai"] for lx in lexemes] == [1, 2, 3, 4, 5]
    assert by["robust"].senses[0].id == "w.robust.1" and by["robust"].ref_ja == "たくましい"
    assert by["debug"].forms == ["debugs", "debugged", "debugging"]
    assert by["query"].forms == ["queries"]
    assert by["optimize"].forms == ["optimizes", "optimized", "optimizing"]
    assert by["ground truth"].id == "w.ground_truth" and by["ground truth"].forms == []


def test_nawl_gloss_and_pos_override_dictionary():
    lexemes, missing = build_deck(
        "nawl", [("parameter", 1), ("vector", 2)], {}, {"parameter": "〈C〉媒介変数"},
        definitions={"parameter": "a limit that affects how something can be done"},
        glosses={"parameter": "パラメーター；媒介変数", "vector": "ベクトル"},
        pos_hints={"parameter": "noun", "vector": "noun"},
    )
    assert not missing
    assert [lx.senses[0].ja for lx in lexemes] == ["パラメーター，媒介変数", "ベクトル"]
    assert lexemes[0].senses[0].en.startswith("a limit") and lexemes[0].decks == {"nawl": 1}


def test_tsl_senses_win_over_other_decks(content_dir):
    with (content_dir / "lexicon" / "nawl.jsonl").open("w", encoding="utf-8") as f:
        f.write(json.dumps({"id": "w.invoice", "lemma": "invoice", "pos": "noun",
                            "senses": [{"id": "w.invoice.1", "ja": "送り状"}], "decks": {"nawl": 7}}, ensure_ascii=False) + "\n")
    lx = load_content(content_dir).lexemes["w.invoice"]
    assert lx.senses[0].ja == "請求書"
    assert lx.decks == {"tsl": 1, "nawl": 7}


def test_guess_pos():
    assert guess_pos("in", ["ins"], "…の中に") == "prep"
    assert guess_pos("quickly", [], "『速く』") == "adv"
    assert guess_pos("submit", ["submits", "submitted"], "〈書類など〉'を'『提出する』") == "verb"


def test_books_and_custom_words_are_read_from_user_dir(content_dir, tmp_path):
    """自分の本・自分で足す語は var/（git 管理外）から読む。content/ には置かない。"""
    from toeic.models import lexeme_id

    user = tmp_path / "user"
    book = user / "books" / "mybook"
    book.mkdir(parents=True)
    (book / "book.yaml").write_text("id: mybook\ntitle: 私の本\n", encoding="utf-8")
    (book / "words.tsv").write_text("no\tlemma\tja\n1\tinvoice\t\n2\tquarterly\t四半期の\n", encoding="utf-8")
    (user / "custom.yaml").write_text(
        "- lemma: itinerary\n  pos: noun\n  senses:\n    - ja: 旅程\n", encoding="utf-8"
    )
    c = load_content(content_dir, user)
    assert not c.errors, c.errors
    assert c.books["mybook"].title == "私の本"
    assert c.lexemes[lexeme_id("invoice")].decks["book:mybook"] == 1
    assert c.lexemes[lexeme_id("quarterly")].decks["book:mybook"] == 2
    assert lexeme_id("itinerary") in c.lexemes
    # 既定では本物の var/ ではなく、テスト用の場所を読む（conftest で差し替え）
    assert not load_content(content_dir).books


def test_user_files_left_in_content_dir_are_reported(content_dir, tmp_path):
    (content_dir / "books" / "old").mkdir(parents=True)
    (content_dir / "lexicon" / "custom.yaml").write_text("[]\n", encoding="utf-8")
    c = load_content(content_dir, tmp_path / "user")
    assert sum("var/" in e for e in c.errors) == 2, c.errors
