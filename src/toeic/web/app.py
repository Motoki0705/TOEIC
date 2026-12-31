"""FastAPI アプリ。画面はサーバ側で描画し、出題・採点だけ JSON API で行う。"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

import markdown
from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from toeic import audio, autostart, config, store
from toeic.content.loader import Content, ContentCache
from toeic.engine import formats, grammar, listen, listening, mastery, srs, vocab
from toeic.engine.apply import ensure_current
from toeic.models import LISTENING_TYPE_JA
from toeic.pipeline import generation_plan
from toeic.web import views
from toeic.web.views import STATUS_JA, dashboard_data

HERE = Path(__file__).parent
_content = ContentCache()
log = logging.getLogger(__name__)


def _db_path() -> Path | None:
    return Path(os.environ["TOEIC_DB"]) if "TOEIC_DB" in os.environ else None


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    # 派生データ（学習状態・推移）の作り方が変わっていたら、解答ログから作り直す
    conn = store.connect(_db_path())
    try:
        ensure_current(conn, _content.get(), store.get_settings(conn))
    finally:
        conn.close()
    yield


app = FastAPI(title="TOEIC Trainer", lifespan=lifespan)
# `toeic serve` が起動したホスト・ポートと、終了の方法を入れる（PC の起動時の登録と「終了する」ボタンで使う）
app.state.serve = {"host": "127.0.0.1", "port": 8000}
app.state.shutdown = None
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")


def _static(name: str) -> str:
    """画面用のファイルの URL。更新時刻を付けて、更新後にブラウザが古い版を使い続けないようにする。"""
    return f"/static/{name}?v={(HERE / 'static' / name).stat().st_mtime_ns:x}"


templates.env.globals["static"] = _static
templates.env.filters["md"] = lambda s: markdown.markdown(s or "")
templates.env.filters["local"] = views.local_time


def get_conn() -> Iterator[Any]:
    conn = store.connect(_db_path())
    try:
        yield conn
    finally:
        conn.close()


def get_content() -> Content:
    return _content.get()


def _render(request: Request, name: str, **ctx: Any) -> HTMLResponse:
    return templates.TemplateResponse(request, name, {"nav": name.split(".")[0], **ctx})


# --------------------------------------------------------------------------- 画面


@app.get("/", response_class=HTMLResponse)
def dashboard(
    request: Request, autostart_set: str = Query("", alias="autostart"),
    conn=Depends(get_conn), content: Content = Depends(get_content),
):
    settings = store.get_settings(conn)
    data = dashboard_data(conn, content, settings, config.utcnow())
    plan = generation_plan(conn, content, settings)
    # 最初に開いたときだけ、PC の起動時に起動するかを聞く（答えは「設定」で変えられる）
    ask = store.get_meta(conn, "autostart_asked") is None and autostart.supported()
    return _render(
        request, "dashboard.html", d=data, plan=plan, errors=content.errors[:5],
        ask_autostart=ask, autostart_on=autostart_set == "on", port=request.app.state.serve["port"],
    )


@app.get("/study/{kind}", response_class=HTMLResponse)
def study(request: Request, kind: str, mode: str = "practice", conn=Depends(get_conn), content: Content = Depends(get_content)):
    if kind not in ("vocab", "grammar", "listening"):
        raise HTTPException(404)
    settings = store.get_settings(conn)
    if kind == "listening":
        return _render(
            request, "listening.html", kind=kind, size=settings["listening_session_size"], s=settings,
            l=listening.summary(conn, content, settings), speeds=listening.SPEEDS,
        )
    size = settings["session_size"] if kind == "vocab" else settings["grammar_session_size"]
    title = {"vocab": "単語", "grammar": "文法（Part 5）"}[kind]
    if kind == "grammar" and mode == "diagnostic":
        title = "文法の診断テスト"
        size = 40
    return _render(request, "study.html", kind=kind, mode=mode, size=size, title=title)


@app.get("/listen", response_class=HTMLResponse)
def listen_index(request: Request, conn=Depends(get_conn), content: Content = Depends(get_content)):
    return _render(request, "listen.html", d=listen.index(conn, content))


@app.post("/listen/texts", response_class=HTMLResponse)
def listen_add_text(
    request: Request, title: str = Form(""), body: str = Form(""),
    conn=Depends(get_conn), content: Content = Depends(get_content),
):
    _same_origin(request)
    try:
        ref = listen.add_text(conn, title, body, config.utcnow())
    except ValueError as e:
        r = _render(request, "listen.html", d=listen.index(conn, content), error=str(e), title=title, body=body)
        r.status_code = 400
        return r
    return RedirectResponse(f"/listen/{ref}", status_code=303)


@app.post("/listen/{ref}/delete")
def listen_delete_text(request: Request, ref: str, conn=Depends(get_conn)):
    _same_origin(request)
    try:
        listen.delete_text(conn, ref)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    return RedirectResponse("/listen#mine", status_code=303)


def _listen_page(request: Request, conn: Any, name: str, data: dict[str, Any]) -> HTMLResponse:
    speed = listening.listening_speed(store.get_settings(conn))
    return _render(request, name, d=data, speed=speed, speeds=listening.SPEEDS)


@app.get("/listen/phrases", response_class=HTMLResponse)
def listen_phrases(request: Request, conn=Depends(get_conn), content: Content = Depends(get_content)):
    return _listen_page(request, conn, "phrases.html", listen.phrases(conn, content))


@app.get("/listen/{ref}", response_class=HTMLResponse)
def listen_passage(request: Request, ref: str, conn=Depends(get_conn), content: Content = Depends(get_content)):
    try:
        data = listen.passage(conn, content, ref)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    return _listen_page(request, conn, "passage.html", data)


@app.get("/progress", response_class=HTMLResponse)
def progress(
    request: Request,
    q: str = "",
    status: str = "all",
    all: bool = False,
    conn=Depends(get_conn),
    content: Content = Depends(get_content),
):
    data = views.progress_data(
        conn, content, store.get_settings(conn), config.utcnow(), q=q, status=status, show_all=all
    )
    return _render(request, "progress.html", p=data)


@app.get("/kcs")
def kc_map_redirect():
    return RedirectResponse("/progress#grammar", status_code=301)


@app.get("/words")
def words_redirect(q: str = ""):
    return RedirectResponse(f"/progress?q={quote(q)}#words" if q else "/progress#words", status_code=301)


@app.get("/kcs/{kc_id}", response_class=HTMLResponse)
def kc_detail(request: Request, kc_id: str, conn=Depends(get_conn), content: Content = Depends(get_content)):
    kc = content.kcs.get(kc_id)
    if kc is None:
        raise HTTPException(404)
    states = mastery.load_kc_states(conn)
    kviews = mastery.kc_views(content, states)
    s = states.get(kc_id, mastery.KCState(kc_id))
    item_ids = content.items_by_kc.get(kc_id, [])
    recent = [
        dict(r)
        for r in conn.execute(
            f"""SELECT at, item_id, correct, response_ms FROM attempts
                WHERE kind='grammar' AND item_id IN ({",".join("?" * len(item_ids))}) ORDER BY id DESC LIMIT 15""",
            item_ids,
        )
    ]
    for r in recent:
        r["stem"] = content.items[r["item_id"]].item.stem
    history = [
        {"at": r["at"], "pct": round(100 * mastery.sigmoid(r["theta"]))}
        for r in conn.execute("SELECT at, theta FROM kc_log WHERE kc_id=? ORDER BY id", (kc_id,))
    ]
    prereqs = [{"id": p, "name": content.kcs[p].name, "pct": round(kviews[p].p * 100)} for p in kc.prerequisites if p in content.kcs]
    dependents = [{"id": k.id, "name": k.name} for k in content.kcs.values() if kc_id in k.prerequisites]
    return _render(
        request,
        "kc_detail.html",
        kc=kc,
        view=kviews[kc_id],
        status_ja=STATUS_JA[kviews[kc_id].status],
        state=s,
        prereqs=prereqs,
        dependents=dependents,
        recent=recent,
        trend={"path": views.line_path([h["pct"] for h in history], 100), "n": len(history)},
    )


@app.get("/words/{sense_id}", response_class=HTMLResponse)
def word_detail(request: Request, sense_id: str, conn=Depends(get_conn), content: Content = Depends(get_content)):
    if sense_id not in content.senses:
        raise HTTPException(404)
    data = views.word_detail(conn, content, store.get_settings(conn), sense_id, config.utcnow())
    return _render(request, "word_detail.html", w=data)


@app.get("/settings", response_class=HTMLResponse)
def settings_page(
    request: Request, conn=Depends(get_conn), content: Content = Depends(get_content), saved: int = 0,
    autostart_result: str = Query("", alias="autostart"),
):
    srv = request.app.state.serve
    try:
        auto = autostart.status(srv["host"], srv["port"])
    except Exception as e:  # OS の登録を読めなくても設定画面は開く
        log.warning("PC の起動時の登録を読めませんでした: %s", e)
        auto = autostart.Status(False, reason=f"登録の状態を読めませんでした（{e}）")
    s = store.get_settings(conn)
    return _render(
        request, "settings.html", s=s, decks=content.decks(), books=content.books, saved=saved,
        vocab_formats=_format_choices(s), listening_types=LISTENING_TYPE_JA, auto=auto, auto_result=autostart_result, port=srv["port"], can_stop=request.app.state.shutdown is not None,
    )


def _format_choices(settings: dict) -> list[dict]:
    """設定画面の「単語の出題形式」（段階ごと）。"""
    on = formats.enabled_formats(settings)
    return [
        {"name": srs.FACET_JA[facet], "desc": srs.FACET_DESC[facet],
         "formats": [{"id": f, "name": formats.FORMATS[f].name, "on": f in on} for f in ids]}
        for facet, ids in formats.FACET_FORMATS.items()
    ]


@app.post("/settings")
def settings_post(
    desired_retention: float = Form(...),
    session_size: int = Form(...),
    grammar_session_size: int = Form(...),
    vocab_decks: str = Form(...),
    vocab_formats: list[str] = Form(list(formats.FORMATS)),
    vocab_new_every: int = Form(2),
    vocab_auto_next: bool = Form(False),
    grammar_target: float = Form(0.72),
    listening_session_size: int = Form(10),
    listening_target: float = Form(0.72),
    listening_speed: float = Form(1.0),
    listening_replay: str = Form("free"),
    listening_accents: list[str] = Form(["us", "uk", "ca", "au"]),
    listening_types: list[str] = Form(list(LISTENING_TYPE_JA)),
    conn=Depends(get_conn),
):
    decks = [d.strip() for d in vocab_decks.replace("\n", ",").split(",") if d.strip()]
    accents = [a for a in ("us", "uk", "ca", "au") if a in listening_accents]
    store.save_settings(
        conn,
        {
            "desired_retention": max(0.75, min(desired_retention, 0.97)),
            "session_size": max(5, min(session_size, 200)),
            "grammar_session_size": max(5, min(grammar_session_size, 100)),
            "vocab_decks": decks or ["tsl"],
            "vocab_formats": [f for f in formats.FORMATS if f in vocab_formats] or ["meaning"],
            "vocab_new_every": max(1, min(vocab_new_every, 10)),
            "vocab_auto_next": vocab_auto_next,
            "grammar_target": max(0.5, min(grammar_target, 0.9)),
            "listening_session_size": max(3, min(listening_session_size, 50)),
            "listening_target": max(0.5, min(listening_target, 0.9)),
            "listening_speed": min(listening.SPEEDS, key=lambda v: abs(v - listening_speed)),
            "listening_replay": "once" if listening_replay == "once" else "free",
            "listening_accents": accents or ["us", "uk", "ca", "au"],
            "listening_types": [t for t in LISTENING_TYPE_JA if t in listening_types] or list(LISTENING_TYPE_JA),
        },
    )
    return RedirectResponse("/settings?saved=1", status_code=303)


def _same_origin(request: Request) -> None:
    """PC の設定を変える操作は、このアプリの画面からだけ受け付ける（ほかのサイトからのフォーム送信を断る）。"""
    origin = request.headers.get("origin")
    if origin and origin != f"{request.url.scheme}://{request.headers.get('host', '')}":
        raise HTTPException(403, "ほかのサイトからの操作は受け付けません")


@app.post("/settings/autostart")
def autostart_post(
    request: Request, enabled: str = Form(""), next_page: str = Form("/settings", alias="next"), conn=Depends(get_conn),
):
    _same_origin(request)
    on = enabled == "1"
    srv = request.app.state.serve
    try:
        if on:
            autostart.enable(srv["host"], srv["port"])
        else:
            autostart.disable()
        result = "on" if on else "off"
    except Exception:  # 登録に失敗したら設定画面で知らせる
        log.exception("PC の起動時の登録を変更できませんでした")
        result = "failed"
    store.set_meta(conn, "autostart_asked", "1")
    conn.commit()
    if next_page == "/" and result != "failed":
        return RedirectResponse(f"/?autostart={result}", status_code=303)
    return RedirectResponse(f"/settings?autostart={result}#autostart", status_code=303)


@app.post("/shutdown", response_class=HTMLResponse)
def shutdown(request: Request):
    _same_origin(request)
    stop = request.app.state.shutdown
    if stop is None:
        raise HTTPException(409, "この起動方法では画面から終了できません（起動したウィンドウで Ctrl+C を押してください）")
    threading.Timer(1.5, stop).start()  # 終了の画面（とスタイル）を返し終えてから止める
    return templates.TemplateResponse(request, "stopped.html", {"nav": "stopped"})


@app.get("/generate", response_class=HTMLResponse)
def generate_page(request: Request, conn=Depends(get_conn), content: Content = Depends(get_content)):
    st = views.generation_status(conn, content, store.get_settings(conn))
    return _render(request, "generate.html", st=st, root=str(config.ROOT))


# --------------------------------------------------------------------------- API


class VocabAnswer(BaseModel):
    token: str
    choice: int | None = None
    text: str | None = None
    ms: int | None = None
    hinted: bool = False


class GrammarAnswer(BaseModel):
    token: str
    choice: int | None = None
    ms: int | None = None


class Flag(BaseModel):
    note: str | None = None


class ListeningAnswer(BaseModel):
    token: str
    answers: list[int | str | None] = []
    plays: int = 1
    rate: float = 1.0
    ms: int | None = None


class Token(BaseModel):
    token: str


@app.get("/api/vocab/next")
def api_vocab_next(audio: bool = False, conn=Depends(get_conn), content: Content = Depends(get_content)):
    settings = store.get_settings(conn)
    now = config.utcnow()
    q = vocab.next_question(conn, content, settings, now, audio=audio)
    if q is None:
        nxt = conn.execute("SELECT MIN(due) FROM cards WHERE kind='vocab'").fetchone()[0]
        return {"done": True, "summary": vocab.day_summary(conn, content, settings, now), "next_due": nxt}
    return q


@app.post("/api/vocab/answer")
def api_vocab_answer(body: VocabAnswer, conn=Depends(get_conn), content: Content = Depends(get_content)):
    try:
        return vocab.answer(
            conn, content, store.get_settings(conn), body.token, config.utcnow(),
            choice=body.choice, text=body.text, response_ms=body.ms, hinted=body.hinted,
        )
    except LookupError as e:
        return JSONResponse({"error": str(e)}, status_code=409)


@app.get("/api/grammar/next")
def api_grammar_next(mode: str = "practice", exclude: str | None = None, conn=Depends(get_conn), content: Content = Depends(get_content)):
    if mode not in ("practice", "diagnostic"):
        raise HTTPException(400)
    q = grammar.next_question(conn, content, store.get_settings(conn), config.utcnow(), mode=mode, exclude_item=exclude)
    if q is None:
        return {"done": True, "reason": "diagnostic_done" if mode == "diagnostic" else "no_items"}
    return q


@app.post("/api/grammar/answer")
def api_grammar_answer(body: GrammarAnswer, conn=Depends(get_conn), content: Content = Depends(get_content)):
    try:
        return grammar.answer(conn, content, store.get_settings(conn), body.token, config.utcnow(), body.choice, body.ms)
    except LookupError as e:
        return JSONResponse({"error": str(e)}, status_code=409)


@app.get("/api/listening/next")
def api_listening_next(exclude: str | None = None, conn=Depends(get_conn), content: Content = Depends(get_content)):
    return listening.next_question(conn, content, store.get_settings(conn), config.utcnow(), exclude_set=exclude)


@app.post("/api/listening/script")
def api_listening_script(body: Token, conn=Depends(get_conn), content: Content = Depends(get_content)):
    try:
        return listening.script(conn, content, body.token)
    except LookupError as e:
        return JSONResponse({"error": str(e)}, status_code=409)


@app.post("/api/listening/answer")
def api_listening_answer(body: ListeningAnswer, conn=Depends(get_conn), content: Content = Depends(get_content)):
    try:
        return listening.answer(
            conn, content, store.get_settings(conn), body.token, config.utcnow(),
            answers=body.answers[:10], plays=body.plays, rate=body.rate, response_ms=body.ms,
        )
    except LookupError as e:
        return JSONResponse({"error": str(e)}, status_code=409)


class Played(BaseModel):
    ref: str


@app.post("/api/listen/played")
def api_listen_played(body: Played, conn=Depends(get_conn), content: Content = Depends(get_content)):
    """長文・言い回しを最後まで聞いた。"""
    try:
        return {"plays": listen.log_play(conn, content, body.ref, config.utcnow())}
    except LookupError as e:
        return JSONResponse({"error": str(e)}, status_code=404)


@app.get("/api/listening/fetch")
def api_listening_fetch_status():
    return audio.FETCH.snapshot()


@app.post("/api/listening/fetch")
def api_listening_fetch(request: Request, content: Content = Depends(get_content)):
    """音声パック（GitHub Releases）のダウンロードを裏で始める。"""
    _same_origin(request)
    state = audio.FETCH
    with state.lock:
        if state.running:
            return state.snapshot()
        names = sorted(audio.missing_packs(set(audio.needed_clips(content)), content.audio_manifest))
        if not names:
            return {**state.snapshot(), "message": "ダウンロードする音声はありません"}
        state.running, state.error, state.message = True, "", "ダウンロードを始めます"

    def run() -> None:
        try:
            audio.fetch_packs(content.audio_packs, content.audio_manifest, names, state=state)
        except Exception as e:  # 画面に理由を出す
            log.exception("音声パックをダウンロードできませんでした")
            state.error = f"ダウンロードできませんでした: {e}"
        finally:
            audio.remove_partial_files()
            state.running = False

    threading.Thread(target=run, daemon=True).start()
    return state.snapshot()


@app.get("/audio/{name}")
def audio_file(name: str):
    key = name.removesuffix(audio.AUDIO_EXT)
    if not name.endswith(audio.AUDIO_EXT) or not audio.KEY_RE.fullmatch(key):
        raise HTTPException(404)
    path = audio.clip_path(key)
    if not path.is_file():
        raise HTTPException(404)
    # ファイル名は中身（モデル・声・英文）から決まるので、ずっとキャッシュしてよい
    return FileResponse(path, media_type="audio/mpeg", headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.post("/api/items/{item_id}/flag")
def api_flag(item_id: str, body: Flag, conn=Depends(get_conn), content: Content = Depends(get_content)):
    if item_id not in content.items and item_id not in content.lsets:
        raise HTTPException(404)
    grammar.flag_item(conn, item_id, (body.note or "")[:500] or None, config.utcnow())
    return {"ok": True}
