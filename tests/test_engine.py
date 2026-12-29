from __future__ import annotations

import json
import random
from datetime import timedelta

from conftest import NOW
from fsrs import Rating

from toeic import store
from toeic.engine import formats, grammar, mastery, srs, vocab
from toeic.engine.apply import rebuild
from toeic.engine.common import iso, put_pending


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
    assert srs.rating_for("recognize", True, 1000, False) == Rating.Easy  # 形式の記録がない古い解答
    # 選ぶ形式は勘でも当たるので、速くても Good まで。入力する形式は Easy まで
    assert srs.rating_for("meaning", True, 1000, False) == Rating.Good
    assert srs.rating_for("spell", True, 1000, False) == Rating.Easy
    assert srs.rating_for("recognize", True, 4000, False) == Rating.Good
    assert srs.rating_for("recognize", True, 9000, False) == Rating.Hard
    assert srs.rating_for("recall", True, 1000, True) == Rating.Hard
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
        seen_types.add("mode:" + q["mode"])
        if q["type"] in ("mcq", "judge"):
            vocab.answer(conn, content, settings, q["token"], now, choice=0, response_ms=3000)
        else:
            vocab.answer(conn, content, settings, q["token"], now, text="x", response_ms=3000)
        now += timedelta(seconds=30)
    return now, seen_types


def test_vocab_has_no_daily_limit(conn, content):
    settings = store.get_settings(conn)
    _, types = run_vocab_session(conn, content, settings, n=80)
    assert "mode:new" in types and "intro" not in types  # 「覚えますか」の確認は無く、いきなり出題する
    s = vocab.day_summary(conn, content, settings, NOW)
    assert "new_limit" not in s
    assert s["new_today"] > 10  # 1 日の上限（以前は 20 語など）で止まらない
    # 覚えたての語も形式を変えながら出る（読み上げ・例文が無ければ「意味を選ぶ」と ○×）
    assert {"fmt:meaning", "fmt:judge"} <= types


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

    for value in (sorted(QUICK), settings["vocab_formats"]):
        got = {_ask(conn, content, "w.attend.1", stability=30, seed=i, enabled=set(value))["format"] for i in range(200)}
        assert got == set(value) - {"item"}  # attend には作成済みの例文問題がない


def _ask(conn, content, sense, stability, state=2, seed=0, now=NOW, enabled=None):
    card = {"card_id": srs.vocab_card_id(sense), "ref": sense, "state": state, "stability": stability}
    return vocab._build_review(conn, content, card, now, random.Random(seed), audio=True, enabled=enabled)


def test_stages_open_as_memory_lasts_longer(conn, content):
    """カードは 1 語義に 1 枚。記憶の持ちが延びるほど、上の段階の形式も混ざる。"""
    def facets(stability, state=2):
        return {_ask(conn, content, "w.attend.1", stability, state, seed=i)["facet"] for i in range(60)}

    assert facets(2) == {"recognize"}
    assert facets(5) == {"recognize", "recall"}
    assert facets(30) == {"recognize", "recall", "use"}
    assert facets(30, state=1) == {"recognize"}
    # 例文が無い語は「用法」を出さない
    assert {_ask(conn, content, "w.invoice.1", 30, seed=i)["facet"] for i in range(60)} == {"recognize", "recall"}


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


def _new_word(conn, content, settings, now=NOW, choice=None, ms=4000):
    """attend を新しい語として出題して答える（既定は「わからない」）。"""
    q = vocab._build_new(conn, content, "w.attend.1", now, random.Random(0))
    assert q["mode"] == "new" and q["format"] == "meaning"
    ans = _correct_answer(q) if choice == "correct" else {"choice": choice}
    return vocab.answer(conn, content, settings, q["token"], now, response_ms=ms, **ans)


def _card(conn, sense="w.attend.1"):
    return conn.execute("SELECT * FROM cards WHERE kind='vocab' AND ref=?", (sense,)).fetchone()


def test_every_format_builds_and_grades(conn, content, monkeypatch):
    settings = store.get_settings(conn)
    _new_word(conn, content, settings)
    card = _card(conn)
    now = NOW
    for fmt, f in formats.FORMATS.items():
        if fmt == "item":
            continue  # attend には作成済みの例文問題がない
        monkeypatch.setattr(formats, "choose_formats", lambda *a, fmt=fmt, **k: [fmt])
        monkeypatch.setattr(vocab, "_last_answer", lambda *a: (None, True))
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
    _new_word(conn, content, settings, choice="correct")
    card = _card(conn)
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
    q = vocab.next_question(conn, content, settings, NOW, random.Random(1))
    assert q["type"] == "mcq" and q["mode"] == "new"
    assert len(set(q["choices"])) == 4
    assert not {"answer", "ja", "example", "info"} & set(q)  # 意味は答えるまで送らない
    fb = vocab.answer(conn, content, settings, q["token"], NOW, choice=0, response_ms=2000)
    assert set(fb) >= {"correct", "answer", "info"}
    later = NOW
    # 同じトークンは 2 回使えない
    import pytest

    with pytest.raises(LookupError):
        vocab.answer(conn, content, settings, q["token"], later, choice=0)


def test_new_word_known_is_checked_once_the_next_day(conn, content):
    """最初の 1 問に正解した語は、翌学習日に 1 回だけ確かめ、正解なら 1 週間以上あける。"""
    settings = store.get_settings(conn)
    fb = _new_word(conn, content, settings, choice="correct")
    assert fb["correct"] and fb["auto_next"]
    tomorrow = srs.study_day_start(NOW) + timedelta(days=1)
    assert _card(conn)["due"] == iso(tomorrow)
    later = tomorrow + timedelta(hours=5)
    q = _ask(conn, content, "w.attend.1", _card(conn)["stability"], now=later, enabled=QUICK)
    vocab.answer(conn, content, settings, q["token"], later, response_ms=4000, **_correct_answer(q))
    assert _card(conn)["due"] > iso(later + timedelta(days=7))

    before = snapshot(conn)
    rebuild(conn, content, settings)
    assert snapshot(conn) == before


def test_new_word_unknown_is_taught_then_asked_again_soon(conn, content):
    """わからなかった語は、答え合わせで意味を見せ、1 分後にもう一度出す（忘れた回数には数えない）。"""
    settings = store.get_settings(conn)
    fb = _new_word(conn, content, settings)
    assert not fb["correct"] and not fb["auto_next"] and fb["info"]["ja"] == "出席する"
    card = _card(conn)
    assert card["due"] == iso(NOW + srs.INTRO_DELAY) and card["lapses"] == 0
    later = NOW + timedelta(minutes=2)
    q = _ask(conn, content, "w.attend.1", None, state=1, now=later)
    vocab.answer(conn, content, settings, q["token"], later, response_ms=4000, **_correct_answer(q))
    assert _card(conn)["due"] <= iso(later + timedelta(minutes=15))


def test_missed_format_is_asked_again(conn, content):
    """間違えた形式で、正解できるまで確かめる。"""
    settings = {**store.get_settings(conn), "vocab_formats": sorted(QUICK)}
    _new_word(conn, content, settings, choice="correct")
    now = NOW + timedelta(days=1)
    q = next(q for i in range(50) if (q := _ask(conn, content, "w.attend.1", 30, seed=i, now=now, enabled=QUICK))["format"] == "pick_en")
    vocab.answer(conn, content, settings, q["token"], now, choice=None, response_ms=4000)
    now += timedelta(minutes=11)
    asked = {_ask(conn, content, "w.attend.1", 1, state=3, seed=i, now=now, enabled=QUICK)["format"] for i in range(20)}
    assert asked == {"pick_en"}
    # その形式を設定で外したら、残りの形式で出す
    assert _ask(conn, content, "w.attend.1", 1, state=3, now=now, enabled={"meaning"})["format"] == "meaning"


def test_half_learned_words_come_before_old_reviews(conn, content):
    """復習がたまっていても、覚えかけの語の確認を後回しにしない。新しい語は設定の割合で混ぜる。"""
    settings = store.get_settings(conn)
    for sense, days in (("w.invoice.1", 30), ("w.submit.1", 20)):
        srs.create_card(conn, srs.vocab_card_id(sense), "vocab", sense, "recognize", NOW - timedelta(days=days))
        srs.review(conn, srs.make_scheduler(0.9, learning_steps=False), srs.vocab_card_id(sense), Rating.Good, NOW - timedelta(days=days))
    _new_word(conn, content, settings)
    now = NOW + timedelta(minutes=2)
    modes = []
    for i in range(6):
        q = vocab.next_question(conn, content, settings, now, random.Random(i))
        modes.append(q["mode"])
        vocab.answer(conn, content, settings, q["token"], now, response_ms=3000, **({"choice": None} if q["type"] in ("mcq", "judge") else {"text": ""}))
        now += timedelta(seconds=1)
    assert modes[:4] == ["learn", "review", "review", "new"]


def test_lookalikes_and_confusers_become_distractors(content_dir, conn):
    from toeic.content.loader import load_content

    words = [("adapt", "適応する"), ("adopt", "採用する"), ("adept", "熟達する"), ("purchase", "購入する"), ("observe", "守る"),
             ("discuss", "話し合う"), ("inspect", "検査する")]
    with (content_dir / "lexicon" / "ai.jsonl").open("w", encoding="utf-8") as f:
        for i, (lemma, ja) in enumerate(words, start=1):
            f.write(json.dumps({"id": f"w.{lemma}", "lemma": lemma, "pos": "verb",
                                "senses": [{"id": f"w.{lemma}.1", "ja": ja}], "decks": {"ai": i}}, ensure_ascii=False) + "\n")
    content = load_content(content_dir)
    lx, sense = content.senses["w.adapt.1"]
    for seed in range(10):
        ds = vocab.pick_distractors(content, lx, sense, random.Random(seed), [], hard=2)
        assert {"w.adopt.1", "w.adept.1"} <= set(ds) and len(ds) == 3
        ds = vocab.pick_distractors(content, lx, sense, random.Random(seed), ["w.discuss.1", "w.inspect.1"])
        assert ds[:2] == ["w.discuss.1", "w.inspect.1"]


def test_old_logs_of_separate_cards_are_merged(conn, content):
    """以前の、段階ごとのカードの解答も、同じ 1 枚のカードに反映する。"""
    settings = store.get_settings(conn)
    old = {"kind": "vocab", "response_ms": 4000, "hinted": 0, "correct": 1, "chosen": None, "item_id": None, "study_day": "2026-11-29"}
    for days, facet, mode, fmt in ((0, "recognize", "intro_known", None), (1, "recall", "learn", "pick_en"), (9, "use", "review", "cloze")):
        store.insert_attempt(conn, {**old, "at": iso(NOW + timedelta(days=days)), "card_id": f"w.attend.1|{facet}", "facet": facet,
                                    "mode": mode, "payload": {"format": fmt} if fmt else {}})
    rebuild(conn, content, settings)
    cards = conn.execute("SELECT card_id, reps FROM cards WHERE kind='vocab'").fetchall()
    assert [tuple(c) for c in cards] == [("w.attend.1|recognize", 3)]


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
