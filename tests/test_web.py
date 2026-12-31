from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from toeic import store
from toeic.web import app as webapp


@pytest.fixture
def client(tmp_path, content):
    db = tmp_path / "web.db"
    c0 = store.connect(db)
    store.save_settings(c0, {"vocab_decks": ["tsl"]})
    c0.close()

    def conn_override():
        c = store.connect(db)
        try:
            yield c
        finally:
            c.close()

    webapp.app.dependency_overrides[webapp.get_conn] = conn_override
    webapp.app.dependency_overrides[webapp.get_content] = lambda: content
    yield TestClient(webapp.app)
    webapp.app.dependency_overrides.clear()


PAGES = [
    "/", "/study/vocab", "/study/grammar", "/study/grammar?mode=diagnostic",
    "/progress", "/progress?q=invoice", "/progress?q=出席", "/progress?status=weak", "/progress?status=mature", "/progress?all=1",
    "/kcs/g.pos.adv_slot", "/words/w.attend.1", "/words/w.invoice.1", "/settings", "/generate", "/study/listening",
    "/listen", "/listen/phrases", "/listen/lost-key-1",
]


@pytest.mark.parametrize("path", PAGES)
def test_pages_render(client, path):
    r = client.get(path)
    assert r.status_code == 200, r.text[:500]
    assert "<html" in r.text
    # dict のメソッド名（items など）をキーにすると Jinja がメソッドを描画してしまう
    assert "built-in method" not in r.text
    assert ">None<" not in r.text


def test_vocab_api_roundtrip(client):
    q = client.get("/api/vocab/next").json()
    assert q["mode"] == "new" and "ja" not in q  # 意味を見せる前に出題する
    fb = client.post("/api/vocab/answer", json={"token": q["token"], "choice": None, "ms": 3000}).json()
    assert not fb["correct"] and fb["info"]["ja"]
    again = client.post("/api/vocab/answer", json={"token": q["token"]})
    assert again.status_code == 409


def test_grammar_api_and_flag(client, content):
    q = client.get("/api/grammar/next").json()
    assert "answer" not in q
    fb = client.post("/api/grammar/answer", json={"token": q["token"], "choice": 0, "ms": 9000}).json()
    assert "explanation" in fb and fb["kcs"]
    r = client.post(f"/api/items/{q['item_id']}/flag", json={"note": "正解が 2 つある"})
    assert r.json() == {"ok": True}
    # 報告した問題はもう出題されない
    for _ in range(10):
        q2 = client.get("/api/grammar/next").json()
        if q2.get("done"):
            break
        assert q2["item_id"] != q["item_id"]
        client.post("/api/grammar/answer", json={"token": q2["token"], "choice": 0})


def test_pages_after_studying(client):
    # 少し学習してから、学習状況と単語の詳細を表示する
    for _ in range(6):
        q = client.get("/api/vocab/next?audio=1").json()
        if q["type"] in ("mcq", "judge"):
            client.post("/api/vocab/answer", json={"token": q["token"], "choice": 0, "ms": 3000})
        else:
            client.post("/api/vocab/answer", json={"token": q["token"], "text": "x", "ms": 3000})
    q = client.get("/api/grammar/next").json()
    client.post("/api/grammar/answer", json={"token": q["token"], "choice": 0, "ms": 9000})
    for path in ["/", "/progress", "/progress?status=learning", "/words/w.invoice.1", "/kcs/" + q["kcs"][0] if q.get("kcs") else "/progress", "/generate"]:
        r = client.get(path)
        assert r.status_code == 200, (path, r.text[:500])
        assert "built-in method" not in r.text and ">None<" not in r.text
    page = client.get("/progress").text
    assert "単語の段階" in page and "invoice" in page
    assert "解答の履歴" in client.get("/words/w.invoice.1").text


def test_old_pages_redirect(client):
    r = client.get("/kcs", follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == "/progress#grammar"
    r = client.get("/words?q=invoice", follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"].startswith("/progress?q=invoice")
    assert client.get("/book").status_code == 404
    assert client.get("/words/w.nothing.1").status_code == 404


def test_generate_page_explains_commands(client):
    page = client.get("/generate").text
    for cmd in ["/generate-items", "/enrich-lexicon", "/generate-items cloze", "toeic validate"]:
        assert cmd in page
    assert "実行のしかた" in page


def test_settings_form(client):
    r = client.post("/settings", data={
        "desired_retention": "0.92", "session_size": "25", "grammar_session_size": "10", "vocab_decks": "tsl, ngsl",
    }, follow_redirects=False)
    assert r.status_code == 303
    page = client.get("/settings").text
    assert 'value="25"' in page and "daily_new_words" not in page


def test_settings_vocab_formats(client):
    base = {"desired_retention": "0.9", "session_size": "20", "grammar_session_size": "10", "vocab_decks": "tsl"}
    assert client.get("/settings").text.count('name="vocab_formats"') == 12
    client.post("/settings", data={**base, "vocab_formats": ["listen", "pick_en", "unknown"]}, follow_redirects=False)
    page = client.get("/settings").text
    on = re.findall(r'name="vocab_formats" value="(\w+)" checked', page)
    assert on == ["listen", "pick_en"]


def test_settings_vocab_pace_and_listening_types(client):
    base = {"desired_retention": "0.9", "session_size": "20", "grammar_session_size": "10", "vocab_decks": "tsl"}
    client.post("/settings", data={**base, "vocab_new_every": "3", "listening_types": ["lc_short", "part2"]}, follow_redirects=False)
    page = client.get("/settings").text
    assert '<option value="3" selected>復習 3 問ごと' in page
    assert re.findall(r'name="listening_types" value="(\w+)" checked', page) == ["lc_short", "part2"]
    assert not re.search(r'name="vocab_auto_next"[^>]*checked', page)  # チェックを外して保存した


def test_settings_grammar_target_and_mixed_decks(client):
    r = client.post("/settings", data={
        "desired_retention": "0.9", "session_size": "20", "grammar_session_size": "10",
        "vocab_decks": "custom, tsl+ai", "grammar_target": "0.82",
    }, follow_redirects=False)
    assert r.status_code == 303
    page = client.get("/settings").text
    assert 'value="0.82" selected' in page
    assert 'value="custom, tsl+ai"' in page
    assert "<code>tsl</code>（14 語）" in page


def test_autostart_is_asked_once(client, fake_autostart):
    assert 'id="ask-autostart"' in client.get("/").text
    r = client.post("/settings/autostart", data={"enabled": "1", "next": "/"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/?autostart=on"
    assert fake_autostart.value == "serve 127.0.0.1:8000"
    assert 'id="ask-autostart"' not in client.get("/").text
    assert "起動するように設定しました" in client.get("/?autostart=on").text


def test_autostart_declined_is_not_asked_again(client, fake_autostart):
    r = client.post("/settings/autostart", data={"enabled": "0", "next": "/"}, follow_redirects=False)
    assert r.headers["location"] == "/?autostart=off"
    assert fake_autostart.value is None
    assert 'id="ask-autostart"' not in client.get("/").text


def test_autostart_not_asked_when_unsupported(client, fake_autostart):
    fake_autostart.unsupported = "この環境では使えません"
    assert 'id="ask-autostart"' not in client.get("/").text
    assert "この環境では使えません" in client.get("/settings").text


def test_settings_autostart_toggle(client, fake_autostart):
    assert 'name="enabled" value="1" >' in client.get("/settings").text  # オフ
    r = client.post("/settings/autostart", data={"enabled": "1", "next": "/settings"}, follow_redirects=False)
    assert r.headers["location"] == "/settings?autostart=on#autostart"
    page = client.get("/settings?autostart=on").text
    assert 'value="1" checked' in page and "登録しました" in page
    # チェックを外して保存（チェックボックスは値が送られない）
    r = client.post("/settings/autostart", data={"next": "/settings"}, follow_redirects=False)
    assert r.headers["location"] == "/settings?autostart=off#autostart"
    assert fake_autostart.value is None


def test_settings_autostart_other_folder(client, fake_autostart):
    fake_autostart.value = "serve 127.0.0.1:9999"
    assert "別のフォルダー" in client.get("/settings").text


def test_autostart_failure_is_shown(client, fake_autostart):
    fake_autostart.fail = True
    r = client.post("/settings/autostart", data={"enabled": "1", "next": "/"}, follow_redirects=False)
    assert r.headers["location"] == "/settings?autostart=failed#autostart"
    assert "変更できませんでした" in client.get("/settings?autostart=failed").text


def test_autostart_rejects_other_sites(client, fake_autostart):
    r = client.post(
        "/settings/autostart", data={"enabled": "1"}, headers={"Origin": "https://example.com"}, follow_redirects=False
    )
    assert r.status_code == 403
    assert fake_autostart.value is None
    ok = client.post(
        "/settings/autostart", data={"enabled": "1"}, headers={"Origin": "http://testserver"}, follow_redirects=False
    )
    assert ok.status_code == 303


def test_shutdown(client, monkeypatch):
    calls = []
    monkeypatch.setitem(webapp.app.state._state, "shutdown", lambda: calls.append(1))
    monkeypatch.setattr(webapp.threading, "Timer", lambda _delay, fn: SimpleNamespace(start=fn))
    assert "TOEIC Trainer を終了する" in client.get("/settings").text
    r = client.post("/shutdown")
    assert r.status_code == 200 and "終了しました" in r.text
    assert calls == [1]


def test_shutdown_unavailable(client):
    assert "TOEIC Trainer を終了する" not in client.get("/settings").text
    assert client.post("/shutdown").status_code == 409


def test_listening_api_and_audio(client, content):
    from toeic import audio

    r = client.get("/api/listening/next")
    assert r.json() == {"done": True, "reason": "no_audio"}
    d = audio.audio_dir()
    d.mkdir(parents=True, exist_ok=True)
    for clips in content.lclips.values():
        for c in clips:
            (d / f"{c.key}.mp3").write_bytes(b"ID3")
    q = client.get("/api/listening/next").json()
    url = q["clips"][0]["url"]
    a = client.get(url)
    assert a.status_code == 200 and a.headers["content-type"] == "audio/mpeg"
    for bad in ("/audio/..%2Fweb.db", "/audio/0123456789abcdef.wav", "/audio/zz.mp3", "/audio/0123456789abcdef.mp3"):
        assert client.get(bad).status_code == 404
    fb = client.post("/api/listening/answer", json={"token": q["token"], "answers": [0, 0, 0], "plays": 2, "rate": 0.9}).json()
    assert fb["set_id"] == q["set_id"] and fb["plays"] == 2
    assert client.post("/api/listening/answer", json={"token": q["token"], "answers": [0]}).status_code == 409
    assert client.post(f"/api/items/{q['set_id']}/flag", json={"note": "音声がおかしい"}).json() == {"ok": True}
    assert client.get("/generate").status_code == 200


def test_listening_settings_saved(client):
    r = client.post("/settings", data={
        "desired_retention": 0.9, "session_size": 20, "grammar_session_size": 10, "vocab_decks": "tsl",
        "listening_session_size": 8, "listening_speed": 0.83, "listening_replay": "once", "listening_accents": ["us", "xx"],
    }, follow_redirects=False)
    assert r.status_code == 303
    page = client.get("/study/listening").text
    assert 'value="0.8" selected' in page and "1 回だけ" in page
