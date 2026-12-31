from __future__ import annotations

import hashlib
import io
import json
import random
import zipfile

import pytest
from conftest import LISTEN_SETS, NOW, PROV
from pydantic import ValidationError

from toeic import audio, pipeline, store
from toeic.content.loader import load_content
from toeic.content.validate import validate_content
from toeic.engine import listening, mastery
from toeic.engine.apply import rebuild
from toeic.models import ListeningSet, split_question_id

# --------------------------------------------------------------------------- データの形


def _set(i: int, **over) -> dict:
    return {**json.loads(json.dumps(LISTEN_SETS[i])), "provenance": PROV, **over}


def test_dictation_blank_must_match_the_line():
    row = _set(1)
    row["questions"][0]["answer_text"] = "8:15"
    with pytest.raises(ValidationError, match="一致しません"):
        ListeningSet.model_validate(row)


def test_part2_needs_a_different_responder():
    with pytest.raises(ValidationError, match="responder"):
        ListeningSet.model_validate(_set(2, responder="Q"))


def test_type_rules_count_choices_and_questions():
    row = _set(3)
    row["questions"] = row["questions"][:2]
    with pytest.raises(ValidationError, match="設問"):
        ListeningSet.model_validate(row)
    row = _set(0)
    row["questions"][0]["choices"] = row["questions"][0]["choices"][:3]
    with pytest.raises(ValidationError, match="選択肢"):
        ListeningSet.model_validate(row)


def test_question_ids_and_loader(content):
    assert len(content.lsets) == 4 and len(content.passages) == 2 and len(content.phrases) == 2
    assert not validate_content(content)
    sid = next(iter(content.lsets))
    assert split_question_id(f"{sid}#2") == (sid, 1)
    assert split_question_id("g-0123456789") is None
    assert sum(len(v) for v in content.lquestions_by_skill.values()) == 6
    part2 = next(r.set for r in content.lsets.values() if r.set.type == "part2")
    clips = content.lclips[part2.id]
    assert [c.kind for c in clips] == ["line", "choice", "choice", "choice"]
    assert clips[0].voice != clips[1].voice


def test_voice_map_separates_same_accent_and_gender(content):
    row = _set(3)
    row["speakers"]["M"] = {"accent": "au", "gender": "female"}
    ls = ListeningSet.model_validate(row)
    voices = audio.voice_map(ls, content.voices)
    assert voices["M"] != voices["W"]


def test_clip_key_changes_with_text_and_voice():
    a = audio.clip_key("m", "Kore", "style", "Hello there.")
    assert a == audio.clip_key("m", "Kore", "style", "Hello   there.")
    assert a != audio.clip_key("m", "Puck", "style", "Hello there.")
    assert a != audio.clip_key("m", "Kore", "style", "Hello here.")


# --------------------------------------------------------------------------- 取り込み


def _draft(tmp_path, rows):
    path = tmp_path / "draft.jsonl"
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return path


def test_check_flags_digits_in_spoken_text_and_duplicates(content, tmp_path):
    new = _set(0)
    new["lines"][0]["text"] = "Our meeting starts at 3:00 in Room 5."
    new.pop("provenance")
    dup = {k: v for k, v in LISTEN_SETS[2].items()}
    report = pipeline.check_listening(content, _draft(tmp_path, [new, dup]))
    msgs = [e["msg"] for e in report["errors"]]
    assert not report["ok"]
    assert any("数字" in m for m in msgs)
    assert any("既存" in m for m in msgs)


def test_blind_hides_answers(tmp_path):
    rows = [{k: v for k, v in r.items()} for r in LISTEN_SETS]
    out = tmp_path / "blind.jsonl"
    assert pipeline.blind_listening(_draft(tmp_path, rows), out) == 4
    text = out.read_text(encoding="utf-8")
    for word in ("answer", "explanation", "skill", "translation", "8:45\"", "accept"):
        assert word not in text
    part2 = json.loads(text.splitlines()[2])
    assert part2["questions"][0]["responses"][0] == "By Thursday at the latest."


def test_reconcile_accepts_only_verified(tmp_path, content_dir):
    content = load_content(content_dir)
    a = _set(0)
    a["lines"][0]["text"] = "The elevator on the east side is closed for repairs today."
    b = _set(2)
    b["lines"][0]["text"] = "Where should I put these boxes?"
    b["questions"][0]["choices"] = ["In the storage room, please.", "Yes, they're heavy.", "At three o'clock."]
    draft = _draft(tmp_path, [a, b])
    verdict = tmp_path / "verdict.jsonl"
    verdict.write_text(
        json.dumps({"n": 1, "natural": True, "answers": [{"chosen": 0, "unique": True, "confidence": 5}]}) + "\n"
        + json.dumps({"n": 2, "natural": True, "answers": [{"chosen": 1, "unique": True, "confidence": 5}]}) + "\n",
        encoding="utf-8",
    )
    report = pipeline.reconcile_listening(content, draft, verdict, "b1", content_dir=content_dir)
    assert len(report["accepted"]) == 1 and len(report["rejected"]) == 1
    again = load_content(content_dir)
    assert len(again.lsets) == 5 and not validate_content(again)


# --------------------------------------------------------------------------- 出題と採点


def _make_audio(content):
    d = audio.audio_dir()
    d.mkdir(parents=True, exist_ok=True)
    for clips in content.lclips.values():
        for c in clips:
            (d / f"{c.key}.mp3").write_bytes(b"ID3")


def test_no_audio_then_questions(conn, content):
    settings = store.get_settings(conn)
    assert listening.next_question(conn, content, settings, NOW)["reason"] == "no_audio"
    _make_audio(content)
    q = listening.next_question(conn, content, settings, NOW, rng=random.Random(1))
    assert q["kind"] == "listening" and q["clips"]
    assert "\"answer\"" not in json.dumps(q["questions"]) and "8:45" not in json.dumps(q)


def test_accent_setting_filters_sets(conn, content):
    _make_audio(content)
    settings = {**store.get_settings(conn), "listening_accents": ["us"]}
    assert all(
        all(sp.accent == "us" for sp in content.lsets[s].set.speakers.values())
        for s in listening.playable_sets(conn, content, settings)
    )


def test_type_setting_removes_dictation(conn, content):
    """書き取りを外すと、出題にも、書き取りでしか問わない技能の習熟にも出ない。"""
    _make_audio(content)
    settings = store.get_settings(conn)
    by_type = {r.set.type: r.set for r in content.lsets.values()}
    skill = by_type["lc_dictation"].questions[0].skill
    names = lambda s: {k["id"] for c in listening.summary(conn, content, s)["categories"] for k in c["skills"]}  # noqa: E731
    assert by_type["lc_dictation"].id in listening.playable_sets(conn, content, settings) and skill in names(settings)
    off = {**settings, "listening_types": [t for t in settings["listening_types"] if t != "lc_dictation"]}
    assert by_type["lc_dictation"].id not in listening.playable_sets(conn, content, off)
    assert names(off) == names(settings) - {skill}
    assert listening.summary(conn, content, off)["sets_total"] == listening.summary(conn, content, settings)["sets_total"] - 1


def test_judge_typed():
    assert listening.judge_typed("8.45", "8:45", []) == (True, False)
    assert listening.judge_typed("Eight forty five", "8:45", ["eight forty-five"]) == (True, False)
    assert listening.judge_typed("a cuple of", "a couple of", []) == (True, True)
    assert listening.judge_typed("8:15", "8:45", []) == (False, False)
    assert listening.judge_typed("", "8:45", []) == (False, False)


def _ask(conn, content, settings, set_type):
    sid = next(s for s, r in content.lsets.items() if r.set.type == set_type)
    return listening._build(conn, content, settings, sid, "practice", NOW, "x", None), content.lsets[sid].set


def test_answer_records_each_question_and_updates_skills(conn, content):
    _make_audio(content)
    settings = store.get_settings(conn)
    q, ls = _ask(conn, content, settings, "part3")
    fb = listening.answer(conn, content, settings, q["token"], NOW, answers=[0, 1, 0], plays=1, rate=1.0)
    assert [r["correct"] for r in fb["results"]] == [True, False, True]
    rows = conn.execute("SELECT item_id, correct FROM attempts WHERE kind='listening' ORDER BY id").fetchall()
    assert [r["item_id"] for r in rows] == [ls.question_id(i) for i in range(3)]
    states = mastery.load_kc_states(conn)
    assert states["l.p3.gist"].p > 0.5 and states["l.p3.detail"].p < 0.5
    # 解答ログから作り直しても同じ状態になる
    before = {k: round(v.theta, 6) for k, v in states.items()}
    rebuild(conn, content, settings)
    assert {k: round(v.theta, 6) for k, v in mastery.load_kc_states(conn).items()} == before
    with pytest.raises(LookupError):
        listening.answer(conn, content, settings, q["token"], NOW, answers=[0, 0, 0])


def test_script_marks_hinted_and_skips_estimation(conn, content):
    settings = store.get_settings(conn)
    q, _ls = _ask(conn, content, settings, "part2")
    data = listening.script(conn, content, q["token"])
    assert len(data["transcript"]) == 1  # 応答 (A)(B)(C) は見せない
    fb = listening.answer(conn, content, settings, q["token"], NOW, answers=[0])
    assert fb["hinted"] and fb["results"][0]["correct"]
    assert "l.p2.wh" not in mastery.load_kc_states(conn)
    assert len(fb["transcript"]) == 4


def test_replays_count_less_than_first_listen():
    assert listening.outcome(True, 1, 1.0) == 1.0
    assert listening.outcome(True, 3, 1.0) < listening.outcome(True, 2, 1.0) < 1.0
    assert listening.outcome(True, 1, 0.8) < 1.0
    assert listening.outcome(False, 1, 1.0) == 0.0


def test_dictation_answer(conn, content):
    settings = store.get_settings(conn)
    q, _ls = _ask(conn, content, settings, "lc_dictation")
    assert q["questions"][0]["answer_mode"] == "typed"
    fb = listening.answer(conn, content, settings, q["token"], NOW, answers=["8.45"])
    assert fb["results"][0]["correct"] and fb["results"][0]["answer_text"] == "8:45"


# --------------------------------------------------------------------------- 音声パック


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_fetch_packs_verifies_hashes():
    good, bad = b"good-audio", b"tampered"
    k1, k2 = "0123456789abcdef", "fedcba9876543210"
    manifest = {
        k1: audio.ClipInfo(key=k1, sha256=hashlib.sha256(good).hexdigest(), bytes=len(good), ms=1000, pack="p1"),
        k2: audio.ClipInfo(key=k2, sha256=hashlib.sha256(b"original").hexdigest(), bytes=len(bad), ms=1000, pack="p1"),
    }
    data = _zip({f"{k1}.mp3": good, f"{k2}.mp3": bad, "../evil.mp3": b"x", "notes.txt": b"x"})
    packs = {"p1": audio.PackInfo(url="https://example.invalid/p1.zip", sha256=hashlib.sha256(data).hexdigest(), bytes=len(data), clips=2)}
    n = audio.fetch_packs(packs, manifest, ["p1"], opener=lambda url, timeout: _Resp(data))
    assert n == 1
    assert audio.clip_path(k1).read_bytes() == good
    assert not audio.clip_path(k2).exists()
    assert sorted(p.name for p in audio.audio_dir().iterdir()) == [f"{k1}.mp3"]
    assert audio.missing_packs({k1, k2}, manifest) == {"p1": 1}

    packs["p1"] = packs["p1"].model_copy(update={"sha256": "0" * 64})
    with pytest.raises(ValueError, match="壊れて"):
        audio.fetch_packs(packs, manifest, ["p1"], opener=lambda url, timeout: _Resp(data))


def test_build_pack_round_trip(tmp_path):
    key = "00112233445566ff"
    audio.audio_dir().mkdir(parents=True)
    audio.clip_path(key).write_bytes(b"abc")
    sha, size = audio.build_pack([key], tmp_path / "p.zip")
    with zipfile.ZipFile(tmp_path / "p.zip") as z:
        assert z.namelist() == [f"{key}.mp3"]
    assert size == (tmp_path / "p.zip").stat().st_size and len(sha) == 64


def test_asr_match_score_uses_closest_script():
    from toeic.tts import match_score

    assert match_score("The shuttle leaves at 8.45.", "The shuttle leaves at eight forty-five.", "The shuttle leaves at 8:45.") == 1.0
    assert match_score("Please call me at three.", "Please call me at three.") == 1.0
    assert match_score("The meeting was cancelled.", "The meeting starts at noon tomorrow.") < 0.85
    # 縮約形・時刻の区切り・英米のつづりの違いは読み違いにしない
    assert match_score("There is a bit of mud.", "There's a bit of mud.") == 1.0
    assert match_score("It was booked for 240.", "It was booked for two forty.", "It was booked for 2:40.") == 1.0
    assert match_score("They come in three colors.", "They come in three colours.") == 1.0
    assert match_score("Meet me at the center.", "Meet me at the centre.") == 1.0
    assert match_score("at 9.15.", "At nine fifteen.") == 1.0
    assert match_score("Locker 24, please.", "Locker twenty-four, please.") == 1.0
    assert match_score("It leaves at 8:45.", "It leaves at eight forty-five.") == 1.0
    assert match_score("Move the self-check outline.", "Move the self-checkout line.") > 0.95
    assert match_score("The key is in my back.", "The key is in my bag.") < 1.0


def test_make_clips_stops_at_daily_quota(monkeypatch):
    from toeic import tts

    calls = []

    def fake(c, key):
        calls.append(c.key)
        if len(calls) >= 2:
            raise tts.QuotaExceeded("generate_requests_per_model_per_day")
        return audio.ClipInfo(key=c.key, sha256="0" * 64, bytes=1, ms=1), {}

    monkeypatch.setattr(tts, "make_clip", fake)
    monkeypatch.setattr(tts, "ffmpeg", lambda: "ffmpeg")
    clips = [audio.Clip(key=f"{i:016x}", kind="line", index=i, speaker="A", text="Hi.", spoken="Hi.", voice="Kore", style="s", model="m") for i in range(20)]
    done, failed, tokens = tts.make_clips(clips, workers=1, key="k")
    assert len(done) == 1 and not failed and tokens["quota"] == 1
    assert len(calls) == 2  # 上限のあとは送らない


def test_batch_payload_and_results():
    import base64 as b64

    from toeic import tts

    clips = [audio.Clip(key=f"{i:016x}", kind="line", index=i, speaker="A", text="Hi.", spoken=f"Hi {i}.", voice="Kore", style="s", model="m") for i in range(3)]
    reqs = tts.batch_payload(clips, "t")["batch"]["inputConfig"]["requests"]["requests"]
    assert [r["metadata"]["key"] for r in reqs] == [c.key for c in clips]
    assert reqs[1]["request"]["contents"][0]["parts"][0]["text"] == "Hi 1."

    def row(data, key=None):
        r = {"response": {"candidates": [{"content": {"parts": [{"inlineData": {"data": b64.b64encode(data).decode()}}]}}]}}
        if key:
            r["metadata"] = {"key": key}
        return r

    keys = [c.key for c in clips]
    job = {"metadata": {"state": "BATCH_STATE_SUCCEEDED"}, "response": {"inlinedResponses": {"inlinedResponses": [
        row(b"b", keys[1]), {"error": {"code": 400}, "metadata": {"key": keys[0]}}, row(b"c", keys[2]), row(b"x", "ffffffffffffffff"),
    ]}}}
    assert tts.batch_state(job) in tts.DONE_STATES
    got = {k: (wav, err) for k, wav, _u, err in tts.batch_results(job, keys)}
    assert got[keys[1]] == (b"b", None) and got[keys[2]] == (b"c", None)
    assert got[keys[0]][0] is None and got[keys[0]][1]
    assert "ffffffffffffffff" not in got
    # metadata が無ければ投入した順で対応させる
    job2 = {"response": {"inlinedResponses": [row(b"1"), row(b"2")]}}
    assert [(k, w) for k, w, _u, _e in tts.batch_results(job2, keys[:2])] == [(keys[0], b"1"), (keys[1], b"2")]
    with pytest.raises(tts.TTSError):
        tts.get_batch("batches/../x", "k")
