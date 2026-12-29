from __future__ import annotations

import json
import random
from datetime import timedelta

from conftest import NOW
from fsrs import Rating

from toeic import store
from toeic.engine import formats, grammar, mastery, srs, vocab
from toeic.engine.apply import rebuild
from toeic.engine.common import put_pending


def snapshot(conn):
    return {
        "cards": [tuple(r) for r in conn.execute("SELECT card_id, fsrs, due, stability, state, reps, lapses, created_day FROM cards ORDER BY card_id")],
        "kc": [tuple(r) for r in conn.execute("SELECT * FROM kc_state ORDER BY kc_id")],
        "items": [tuple(r) for r in conn.execute("SELECT * FROM item_state ORDER BY item_id")],
        "card_log": [tuple(r) for r in conn.execute("SELECT card_id, at, rating, state, stability, due FROM card_log ORDER BY id")],
        "kc_log": [tuple(r) for r in conn.execute("SELECT kc_id, at, theta FROM kc_log ORDER BY id")],
    }


def test_mixed_decks_interleave_by_progress(conn, content_dir):
    from toeic.content.loader import load_content

    with (content_dir / "lexicon" / "ai.jsonl").open("w", encoding="utf-8") as f:
        for i, (lemma, ja) in enumerate([("latency", "遅延"), ("throughput", "処理量")], start=1):
            f.write(json.dumps({"id": f"w.{lemma}", "lemma": lemma, "pos": "noun",
                                "senses": [{"id": f"w.{lemma}.1", "ja": ja}], "decks": {"ai": i}}, ensure_ascii=False) + "\n")
    content = load_content(content_dir)
    settings = store.get_settings(conn)

    queue = vocab.sense_queue(content, {**settings, "vocab_decks": ["tsl", "ai"]})
    assert queue[-2:] == ["w.latency.1", "w.throughput.1"]  # 順に出す

    queue = vocab.sense_queue(content, {**settings, "vocab_decks": ["tsl+ai"]})
    # tsl は 14 語、ai は 2 語。同じ割合ずつ進む（ai の 1 語目は tsl の半分ほどの所）
    assert 5 <= queue.index("w.latency.1") <= 8
    assert queue.index("w.throughput.1") >= 13
    assert vocab.deck_order(content, {"vocab_decks": ["custom", "tsl+ai", "tsl", "ai+custom"]}) == [["custom"], ["tsl", "ai"]]


def test_grammar_target_prefers_easier_items(conn, content):
    easy = "g.pos.adj_slot"
    items = content.items_by_kc[easy]
    priors = {iid: content.items[iid].item.difficulty_prior for iid in items}
    # 易しめ（0.82）は予測正答率の高い問題、難しめ（0.62）は低い問題を選ぶ
    for iid, b in zip(items, [-2.0, 0.0, 1.0], strict=True):
        content.items[iid].item.difficulty_prior = b
    try:
        rng = random.Random(0)
        pick = lambda t: grammar.pick_item(conn, content, easy, 0.0, NOW, rng, set(), {}, t)  # noqa: E731
        assert content.items[pick(0.85)].item.difficulty_prior == -2.0
        assert content.items[pick(0.5)].item.difficulty_prior == 0.0
        assert content.items[pick(0.3)].item.difficulty_prior == 1.0
    finally:
        for iid, b in priors.items():
            content.items[iid].item.difficulty_prior = b
    assert grammar.grammar_target({"grammar_target": 0.99}) == 0.9
    assert grammar.grammar_target({}) == mastery.TARGET_SUCCESS


def test_rating_thresholds():
    assert srs.rating_for("recognize", False, 1000, False) == Rating.Again
    assert srs.rating_for("recognize", True, 1000, False) == Rating.Easy
    assert srs.rating_for("recognize", True, 4000, False) == Rating.Good
    assert srs.rating_for("recognize", True, 9000, False) == Rating.Hard
    assert srs.rating_for("recall", True, 1000, True) == Rating.Hard
    # 勘で当たりやすい形式（○×・英語を選ぶ）は速くても Good まで
    assert srs.rating_for("judge", True, 500, False) == Rating.Good
    assert srs.rating_for("pick_en", True, 500, False) == Rating.Good
    # 形式ごとに時間の基準がちがう（入力する形式は遅めでも Good）
    assert srs.rating_for("cloze_type", True, 12000, False) == Rating.Good
    assert srs.rating_for("meaning", True, 12000, False) == Rating.Hard
    # 入力する形式は、5 文字を超える長い語ほど基準を延ばす（短い語は元のまま）
    assert srs.rating_for("spell", True, 17000, False, letters=5) == Rating.Hard
    assert srs.rating_for("spell", True, 17000, False, letters=7) == Rating.Good  # 15 + 2 × 1.5 秒まで
    assert srs.rating_for("spell", True, 16000, False, letters=3) == Rating.Hard
    assert srs.rating_for("scramble", True, 26000, False, letters=10) == Rating.Good  # 20 + 5 × 2 秒まで
    assert srs.rating_for("scramble", True, 7000, False, letters=10) == Rating.Easy  # 6 + 5 × 0.6 秒より速い
    assert srs.rating_for("meaning", True, 12000, False, letters=12) == Rating.Hard  # 選ぶ形式は文字数を見ない
    assert formats.letters("cross-validation") == 15 and formats.letters(None) == 0


def test_elo_outcome_time_penalty():
    assert mastery.outcome(False, 5000) == 0.0
    assert mastery.outcome(True, 5000) == 1.0
    assert 0.6 <= mastery.outcome(True, 60_000) < 1.0


def run_vocab_session(conn, content, settings, n=30, start=NOW):
    rng = random.Random(0)
    now = start
    seen_types = set()
    for _ in range(n):
        q = vocab.next_question(conn, content, settings, now, rng)
        if q is None:
            break
        seen_types.add(q["type"])
        if "format" in q:
            seen_types.add("fmt:" + q["format"])
        now += timedelta(seconds=5)
        if q["type"] == "intro":
            vocab.answer(conn, content, settings, q["token"], now, known=False, response_ms=3000)
        elif q["type"] in ("mcq", "judge"):
            vocab.answer(conn, content, settings, q["token"], now, choice=0, response_ms=3000)
        else:
            vocab.answer(conn, content, settings, q["token"], now, text="x", response_ms=3000)
        now += timedelta(seconds=30)
    return now, seen_types


def test_vocab_has_no_daily_limit(conn, content):
    settings = store.get_settings(conn)
    _, types = run_vocab_session(conn, content, settings, n=80)
    assert "intro" in types
    s = vocab.day_summary(conn, content, settings, NOW)
    assert "new_limit" not in s
    assert s["new_today"] > 10  # 1 日の上限（以前は 20 語など）で止まらない
    # 復習は形式を変えながら出る
    assert len({t for t in types if t.startswith("fmt:")}) >= 3


def test_format_material(content):
    assert formats.material(content, "w.attend.1") == {"example", "family"}
    assert formats.material(content, "w.submit.1") == {"example"}  # 品詞のちがう派生語が 1 つだけ
    assert formats.material(content, "w.invoice.1") == set()
    every = set(formats.FORMATS)
    assert formats.use_available(content, "w.attend.1", every)
    assert not formats.use_available(content, "w.invoice.1", every)
    assert not formats.use_available(content, "w.attend.1", QUICK)
    span = formats.find_example(content.lexemes["w.attend"], content.lexemes["w.attend"].senses[0])
    assert span.surface == "attend" and span.before == "All staff are required to "


QUICK = {"meaning", "listen", "pick_en"}


def test_only_enabled_formats_are_asked(conn, content):
    """設定で外した形式は、どの段階・どの教材でも出さない。"""
    assert store.DEFAULT_SETTINGS["vocab_formats"] == list(formats.FORMATS)
    settings = store.get_settings(conn)
    rng = random.Random(0)
    for facet in srs.FACETS:
        for available in (set(), {"example", "family", "items", "audio"}):
            order = formats.choose_formats(facet, available, True, rng, enabled=QUICK)
            assert order and set(order) <= QUICK, (facet, order)

    # 以前の設定（all / choice）も読める。「意味」の形式が無ければ補う
    assert formats.enabled_formats({"vocab_formats": "all"}) == set(formats.FORMATS)
    assert formats.enabled_formats({"vocab_formats": "choice"}) == {f.id for f in formats.FORMATS.values() if f.choice}
    assert formats.enabled_formats({"vocab_formats": ["pick_en"]}) == {"meaning", "pick_en"}

    srs.create_card(conn, srs.vocab_card_id("w.invoice.1", "recall"), "vocab", "w.invoice.1", "recall", NOW)
    for value, want in ((sorted(QUICK), {"pick_en"}), (settings["vocab_formats"], {"pick_en", "scramble", "spell", "dictation"})):
        got = {
            vocab.next_question(conn, content, {**settings, "vocab_formats": value}, NOW, random.Random(seed), audio=True)["format"]
            for seed in range(80)
        }
        assert got == want


def test_stage_without_formats_is_hidden_and_not_unlocked(conn, content):
    """形式を 1 つも選んでいない段階は、出題・復習待ちの数・解放の対象にしない。"""
    settings = {**store.get_settings(conn), "vocab_formats": sorted(QUICK)}
    srs.create_card(conn, srs.vocab_card_id("w.invoice.1", "use"), "vocab", "w.invoice.1", "use", NOW)
    assert vocab.day_summary(conn, content, settings, NOW)["due_now"] == 0
    assert vocab.day_summary(conn, content, store.get_settings(conn), NOW)["due_now"] == 1
    assert vocab.next_question(conn, content, settings, NOW, random.Random(0))["type"] == "intro"

    known = {"kind": "vocab", "facet": "recognize", "mode": "intro_known", "correct": 1, "response_ms": 1000, "hinted": 0,
             "item_id": None, "chosen": None, "payload": {}, "at": NOW.isoformat(), "card_id": "w.attend.1|recognize"}
    from toeic.engine.apply import apply_attempt

    assert "unlocked" not in apply_attempt(conn, content, {**settings, "vocab_formats": ["meaning"]}, known)
    known["card_id"] = "w.submit.1|recognize"
    assert apply_attempt(conn, content, settings, known).get("unlocked") == "recall"


def test_choose_formats_respects_material(content):
    rng = random.Random(0)
    for settled in (False, True):
        for _ in range(30):
            order = formats.choose_formats("recognize", set(), settled, rng)
            assert "listen" not in order and "context" not in order
            assert "meaning" in order
            order = formats.choose_formats("use", set(), settled, rng)
            assert order == ["spell"]  # 教材がなければ最後の手段
    # 前回と同じ形式は出にくい
    firsts = [formats.choose_formats("recall", set(), False, rng, avoid=("pick_en", None))[0] for _ in range(300)]
    assert firsts.count("pick_en") < 300 * 3 / 6 * 0.5


def _correct_answer(q: dict) -> dict:
    """attend（出席する）の問題の正解。"""
    if q["type"] in ("typing", "scramble"):
        return {"text": "attend"}
    if q["type"] == "judge":
        return {"choice": 0 if q["statement"] == "出席する" else 1}
    target = "出席する" if q["format"] in ("meaning", "listen", "context") else "attend"
    return {"choice": q["choices"].index(target)}


def test_every_format_builds_and_grades(conn, content, monkeypatch):
    settings = store.get_settings(conn)
    intro = vocab._build_intro(conn, content, "w.attend.1", NOW)
    vocab.answer(conn, content, settings, intro["token"], NOW, known=False)
    card = conn.execute("SELECT * FROM cards WHERE card_id=?", (srs.vocab_card_id("w.attend.1", "recognize"),)).fetchone()
    now = NOW
    for fmt, f in formats.FORMATS.items():
        if fmt == "item":
            continue  # attend には作成済みの例文問題がない
        monkeypatch.setattr(formats, "choose_formats", lambda *a, fmt=fmt, **k: [fmt])
        q = vocab._build_review(conn, content, card, now, random.Random(0), audio=True)
        assert q["format"] == fmt and q["format_name"] == f.name
        assert not {"answer", "accept", "answer_text", "choice_senses"} & set(q)
        if f.facet != "recognize":
            assert "attend" not in q.get("prompt", "").lower()  # 問題文に答えが出ていない
        if fmt == "scramble":
            assert sorted(q["tiles"]) == sorted("attend")
        if q["type"] in ("mcq", "judge"):
            assert len(set(q["choices"])) == len(q["choices"]) >= 2
        now += timedelta(minutes=1)
        fb = vocab.answer(conn, content, settings, q["token"], now, response_ms=4000, **_correct_answer(q))
        assert fb["correct"], fmt
        assert fb["format_name"] == f.name
        row = conn.execute("SELECT payload FROM attempts ORDER BY id DESC LIMIT 1").fetchone()
        assert f'"format": "{fmt}"' in row["payload"]
    # 形式つきの解答もログから同じ状態を再計算できる
    before = snapshot(conn)
    rebuild(conn, content, settings)
    assert snapshot(conn) == before


def test_judge_wrong_sense_is_remembered_as_confuser(conn, content, monkeypatch):
    settings = store.get_settings(conn)
    intro = vocab._build_intro(conn, content, "w.attend.1", NOW)
    vocab.answer(conn, content, settings, intro["token"], NOW, known=False)
    card = conn.execute("SELECT * FROM cards WHERE card_id=?", (srs.vocab_card_id("w.attend.1", "recognize"),)).fetchone()
    monkeypatch.setattr(formats, "choose_formats", lambda *a, **k: ["judge"])
    for seed in range(20):
        q = vocab._build_review(conn, content, card, NOW, random.Random(seed))
        if q["statement"] != "出席する":
            break
    fb = vocab.answer(conn, content, settings, q["token"], NOW, choice=0)  # ちがう意味に ○
    assert not fb["correct"]
    row = conn.execute("SELECT payload FROM attempts ORDER BY id DESC LIMIT 1").fetchone()
    assert "chosen_sense" in row["payload"]


def test_vocab_mcq_has_distinct_choices_and_hidden_answer(conn, content):
    settings = store.get_settings(conn)
    rng = random.Random(1)
    q = vocab.next_question(conn, content, settings, NOW, rng)
    assert q["type"] == "intro"
    vocab.answer(conn, content, settings, q["token"], NOW, known=False)
    later = NOW + timedelta(minutes=5)
    q = vocab.next_question(conn, content, settings, later, rng)
    # 学習中の 1 枚目は時間がたてば出題される（もしくは次の新出語）
    while q and q["type"] == "intro":
        vocab.answer(conn, content, settings, q["token"], later, known=False)
        later += timedelta(minutes=5)
        q = vocab.next_question(conn, content, settings, later, rng)
    assert q["type"] == "mcq"
    assert len(set(q["choices"])) == 4
    assert "answer" not in q
    fb = vocab.answer(conn, content, settings, q["token"], later, choice=0, response_ms=2000)
    assert set(fb) >= {"correct", "answer", "info"}
    # 同じトークンは 2 回使えない
    import pytest

    with pytest.raises(LookupError):
        vocab.answer(conn, content, settings, q["token"], later, choice=0)


def _due(conn, card_id):
    return conn.execute("SELECT due FROM cards WHERE card_id=?", (card_id,)).fetchone()[0]


def test_known_word_recall_needs_one_correct_answer(conn, content, monkeypatch):
    """「もう知っている」語の英語の段階は、1 回正解すれば日単位の間隔に移る（1 分後・10 分後に続けて出さない）。"""
    settings = store.get_settings(conn)
    intro = vocab._build_intro(conn, content, "w.attend.1", NOW)
    vocab.answer(conn, content, settings, intro["token"], NOW, known=True)
    cid = srs.vocab_card_id("w.attend.1", "recall")
    card = conn.execute("SELECT * FROM cards WHERE card_id=?", (cid,)).fetchone()
    assert card is not None  # 意味が長い間隔から始まるので、翌学習日から英語の段階
    later = NOW + timedelta(days=1)
    monkeypatch.setattr(formats, "choose_formats", lambda *a, **k: ["pick_en"])
    q = vocab._build_review(conn, content, card, later, random.Random(0))
    vocab.answer(conn, content, settings, q["token"], later, response_ms=2000, **_correct_answer(q))
    assert _due(conn, cid) >= (later + timedelta(days=1)).isoformat()


def test_upper_stage_wrong_answer_uses_short_steps(conn, content, monkeypatch):
    """英語・用法の段階でも、不正解なら数分後にもう一度出し、次に正解したら日単位の間隔にする。"""
    settings = store.get_settings(conn)
    cid = srs.vocab_card_id("w.attend.1", "recall")
    srs.create_card(conn, cid, "vocab", "w.attend.1", "recall", NOW)
    monkeypatch.setattr(formats, "choose_formats", lambda *a, **k: ["spell"])
    q = vocab._build_review(conn, content, conn.execute("SELECT * FROM cards WHERE card_id=?", (cid,)).fetchone(), NOW, random.Random(0))
    vocab.answer(conn, content, settings, q["token"], NOW, text="atend", response_ms=3000)
    assert _due(conn, cid) <= (NOW + timedelta(minutes=5)).isoformat()
    later = NOW + timedelta(minutes=2)
    q = vocab._build_review(conn, content, conn.execute("SELECT * FROM cards WHERE card_id=?", (cid,)).fetchone(), later, random.Random(0))
    vocab.answer(conn, content, settings, q["token"], later, text="attend", response_ms=3000)
    assert _due(conn, cid) >= (later + timedelta(days=1)).isoformat()


def test_new_word_keeps_short_steps(conn, content, monkeypatch):
    """「覚える」を押した語（意味の段階）は、これまでどおり短いステップで同じ日にもう一度出す。"""
    settings = store.get_settings(conn)
    intro = vocab._build_intro(conn, content, "w.attend.1", NOW)
    vocab.answer(conn, content, settings, intro["token"], NOW, known=False)
    cid = srs.vocab_card_id("w.attend.1", "recognize")
    monkeypatch.setattr(formats, "choose_formats", lambda *a, **k: ["meaning"])
    later = NOW + timedelta(minutes=1)
    q = vocab._build_review(conn, content, conn.execute("SELECT * FROM cards WHERE card_id=?", (cid,)).fetchone(), later, random.Random(0))
    vocab.answer(conn, content, settings, q["token"], later, response_ms=4000, **_correct_answer(q))
    assert _due(conn, cid) <= (later + timedelta(minutes=15)).isoformat()


def test_known_word_gets_long_interval(conn, content):
    settings = store.get_settings(conn)
    q = vocab.next_question(conn, content, settings, NOW, random.Random(0))
    vocab.answer(conn, content, settings, q["token"], NOW, known=True)
    due = conn.execute("SELECT due FROM cards WHERE card_id=?", (srs.vocab_card_id(q["lemma"] and f"w.{q['lemma']}.1", "recognize"),)).fetchone()[0]
    assert due > (NOW + timedelta(days=1)).isoformat()


def test_grammar_flow_and_elo(conn, content):
    settings = store.get_settings(conn)
    rng = random.Random(0)
    q = grammar.next_question(conn, content, settings, NOW, rng=rng)
    assert q and q["kind"] == "grammar" and "answer" not in q
    # 前提のない KC から出題される（副詞は形容詞が前提）
    item = content.items[q["item_id"]].item
    assert item.kcs[0] in ("g.pos.adj_slot", "g.verb.voice")
    fb = grammar.answer(conn, content, settings, q["token"], NOW, item.answer, 8000)
    assert fb["correct"]
    k = fb["kcs"][0]
    assert k["p_after"] > k["p_before"]


def test_grammar_misconception_feedback(conn, content):
    settings = store.get_settings(conn)
    adv_item = next(content.items[i].item for i in content.items_by_kc["g.pos.adv_slot"] if content.items[i].item.distractor_kcs)
    token = put_pending(conn, {"type": "mcq", "item_id": adv_item.id, "mode": "practice", "card_id": None, "answer": adv_item.answer}, NOW)
    fb = grammar.answer(conn, content, settings, token, NOW, 1, 10000)
    assert not fb["correct"]
    assert fb["misconception"] == "形容詞"


def test_diagnostic_covers_each_kc_once(conn, content):
    settings = store.get_settings(conn)
    now = NOW
    kcs = []
    for _ in range(10):
        q = grammar.next_question(conn, content, settings, now, mode="diagnostic", rng=random.Random(0))
        if q is None:
            break
        kcs.append(content.items[q["item_id"]].item.kcs[0])
        grammar.answer(conn, content, settings, q["token"], now, 0, 10000)
        now += timedelta(minutes=1)
    assert sorted(kcs) == sorted(content.kcs)


def test_mastery_after_many_correct(conn, content):
    settings = store.get_settings(conn)
    now = NOW
    kc = "g.pos.adj_slot"
    ids = content.items_by_kc[kc]
    for i in range(10):
        item = content.items[ids[i % len(ids)]].item
        token = put_pending(conn, {"type": "mcq", "item_id": item.id, "mode": "practice", "card_id": None, "answer": item.answer}, now)
        grammar.answer(conn, content, settings, token, now, item.answer, 8000)
        now += timedelta(minutes=1)
    s = mastery.get_kc_state(conn, kc)
    assert s.mastered_at is not None
    assert conn.execute("SELECT COUNT(*) FROM cards WHERE kind='kc' AND ref=?", (kc,)).fetchone()[0] == 1
    views = mastery.kc_views(content, mastery.load_kc_states(conn))
    assert views["g.pos.adv_slot"].readiness == 1.0


def test_rebuild_is_deterministic(conn, content):
    settings = store.get_settings(conn)
    now, _ = run_vocab_session(conn, content, settings, n=40)
    rng = random.Random(3)
    for _ in range(5):
        q = grammar.next_question(conn, content, settings, now, rng=rng)
        grammar.answer(conn, content, settings, q["token"], now, rng.randrange(4), 12000)
        now += timedelta(minutes=1)
    before = snapshot(conn)
    assert before["card_log"] and before["kc_log"]
    n = rebuild(conn, content, settings)
    assert n > 0
    assert snapshot(conn) == before
