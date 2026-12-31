"""聞く教材（長文・言い回し・自分の英文）。"""

from __future__ import annotations

import json
import re

import pytest
from conftest import NOW, PASSAGES, PHRASES, PROV
from pydantic import ValidationError
from test_web import client  # noqa: F401

from toeic import audio, pipeline, store
from toeic.content.loader import load_content
from toeic.content.validate import validate_content
from toeic.engine import listen
from toeic.engine.apply import rebuild
from toeic.models import Passage, Phrase


def _data(html: str) -> dict:
    return json.loads(re.search(r'id="listen-data">(.*?)</script>', html, re.S).group(1))


def test_same_character_keeps_the_same_voice(content):
    one, two = content.extra_clips["lost-key-1"], content.extra_clips["lost-key-2"]
    voice = lambda clips: {c.speaker: c.voice for c in clips}  # noqa: E731
    assert voice(one) == voice(two) and one[0].voice != one[1].voice
    assert one[0].key == two[0].key and one[1].key != two[1].key  # 同じ声・同じ英文なら音声も共通
    assert "audiobook" in one[0].style and "Mia" not in one[0].style


def test_phrase_clips_change_voice_for_each_example(content):
    p = next(p for p in content.phrases.values() if len(p.examples) == 2)
    clips = content.extra_clips[p.id]
    assert [c.kind for c in clips] == ["phrase", "example", "example"]
    assert clips[0].spoken == "be out of something" and clips[0].voice == clips[1].voice != clips[2].voice


def test_needed_clips_include_material_only_when_approved(content):
    keys = {c.key for c in content.extra_clips["lost-key-2"]}
    assert keys <= set(audio.needed_clips(content))
    content.passages["lost-key-2"].status = "retired"
    assert not keys <= set(audio.needed_clips(content))


def test_model_rules():
    row = {**PASSAGES[0], "provenance": PROV}
    with pytest.raises(ValidationError, match="聞き分けられません"):
        Passage.model_validate({**row, "speakers": {n: {"accent": "us", "gender": "male"} for n in ("Mia", "Tom")}})
    with pytest.raises(ValidationError, match="series"):
        Passage.model_validate({**row, "episode": None})
    with pytest.raises(ValidationError, match="phrase_say"):
        Phrase.model_validate({**PHRASES[0], "phrase_say": None, "provenance": PROV})
    with pytest.raises(ValidationError, match="hit"):
        Phrase.model_validate({**PHRASES[1], "examples": [{"text": "Hello there.", "hit": "Bye", "ja": "やあ"}], "provenance": PROV})


def test_add_material_checks_everything_before_writing(content, content_dir, tmp_path):
    good = {**PASSAGES[0], "id": "new-story", "series": None, "series_ja": None, "episode": None}
    bad = {**good, "id": "bad-story", "lines": [{**ln, "say": None} for ln in good["lines"]]}  # 9:15 を数字のまま読ませる
    draft = tmp_path / "draft.jsonl"
    draft.write_text("\n".join(json.dumps(r) for r in (good, bad)), encoding="utf-8")
    report = pipeline.add_listen_material(content, draft, "b1", "test", content_dir)
    assert len(report["errors"]) == 1 and "9:15" in report["errors"][0]["msg"]
    assert "new-story" not in load_content(content_dir).passages
    phrase = {"scene": "phone", "phrase": "I'm calling about ~", "phrase_say": "I'm calling about something", "ja": "〜の件で電話しています",
              "examples": [{"text": "I'm calling about my order.", "hit": "calling about", "ja": "注文の件でお電話しました。"}]}
    draft.write_text("\n".join(json.dumps(r) for r in (good, phrase)), encoding="utf-8")
    assert pipeline.add_listen_material(content, draft, "b1", "test", content_dir) == {"passages": 1, "phrases": 1, "errors": []}
    after = load_content(content_dir)
    assert "new-story" in after.passages and len(after.phrases) == 3 and not validate_content(after)
    assert "もうあります" in pipeline.add_listen_material(after, draft, "b2", "test", content_dir)["errors"][0]["msg"]


def test_split_sentences():
    text = 'Dr. Smith arrived at 9 a.m. "Is it ready?" she asked. It cost $3.50.\n\nWe met Mr. Lee.\nHe smiled!'
    assert listen.split_sentences(text) == [
        ("Dr. Smith arrived at 9 a.m.", True), ('"Is it ready?" she asked.', False), ("It cost $3.50.", False),
        ("We met Mr. Lee.", True), ("He smiled!", False),
    ]
    long = "word, " * 100 + "end."
    parts = [t for t, _ in listen.split_sentences(long)]
    assert max(map(len, parts)) <= listen.MAX_CHUNK and " ".join(parts) == long


def test_passage_page_and_play_count(client, content):  # noqa: F811
    d = _data(client.get("/listen/lost-key-1").text)
    assert d["next"] == {"id": "lost-key-2", "title": "その2", "episode": 2}
    assert [ln["head"] for ln in d["lines"]] == [True, True, False, True, True]
    assert {ln["url"] for ln in d["lines"]} == {None}  # 音声が無ければブラウザの音声で読む
    clip = content.extra_clips["lost-key-1"][0]
    audio.audio_dir().mkdir(parents=True, exist_ok=True)
    audio.clip_path(clip.key).write_bytes(b"ID3")
    assert _data(client.get("/listen/lost-key-1").text)["lines"][0]["url"] == f"/audio/{clip.key}.mp3"
    for n in (1, 2):
        assert client.post("/api/listen/played", json={"ref": "lost-key-1"}).json() == {"plays": n}
    assert "✓ 2 回" in client.get("/listen").text
    assert client.post("/api/listen/played", json={"ref": "nope"}).status_code == 404
    assert client.get("/listen/nope").status_code == 404 and client.get("/listen/my-1").status_code == 404


def test_phrases_page_is_ordered_by_scene(client):  # noqa: F811
    d = _data(client.get("/listen/phrases").text)
    assert [s["id"] for s in d["scenes"]] == ["request", "trouble"] == [p["scene"] for p in d["phrases"]]
    assert client.post("/api/listen/played", json={"ref": d["phrases"][0]["id"]}).json() == {"plays": 1}


def test_my_text_is_saved_escaped_and_deleted(client):  # noqa: F811
    r = client.post("/listen/texts", data={"title": "", "body": "Hello </script><b>there</b>. It works."}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/listen/my-1"
    html = client.get("/listen/my-1").text
    assert "</script><b>" not in html and [ln["text"] for ln in _data(html)["lines"]] == ["Hello </script><b>there</b>.", "It works."]
    assert client.post("/api/listen/played", json={"ref": "my-1"}).json() == {"plays": 1}
    bad = client.post("/listen/texts", data={"title": "t", "body": "日本語だけ"})
    assert bad.status_code == 400 and "日本語だけ" in bad.text and "英文を貼り付けて" in bad.text
    assert client.post("/listen/texts", data={"body": "Hi there."}, headers={"origin": "https://evil.example"}).status_code == 403
    assert client.post("/listen/my-1/delete", follow_redirects=False).status_code == 303
    assert client.get("/listen/my-1").status_code == 404
    assert client.post("/listen/lost-key-1/delete").status_code == 404


def test_rebuild_keeps_play_log(conn, content):
    listen.log_play(conn, content, "lost-key-1", NOW)
    ref = listen.add_text(conn, "Note", "One more line.", NOW)
    rebuild(conn, content, store.get_settings(conn))
    assert listen.play_counts(conn) == {"lost-key-1": 1} and listen.my_text(conn, ref)["title"] == "Note"
