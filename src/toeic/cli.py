"""コマンドライン（`uv run toeic ...`）。Web サーバの起動と、サブエージェントが使う教材パイプライン。"""

from __future__ import annotations

import contextlib
import csv
import json
import sys
from pathlib import Path

import typer
import yaml

from toeic import config, pipeline, store
from toeic.content.loader import load_content
from toeic.content.validate import validate_content

# Windows では出力の文字コードが既定で cp932 になり、✓ などの記号で止まるので UTF-8 にする
if sys.platform == "win32":
    for _stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError):
            _stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

app = typer.Typer(help="TOEIC 語彙・文法トレーナー", no_args_is_help=True, add_completion=False)
items_app = typer.Typer(help="問題（content/items）の生成パイプライン", no_args_is_help=True)
lexicon_app = typer.Typer(help="語彙の補強パイプライン", no_args_is_help=True)
book_app = typer.Typer(help="自分の本の語リスト（var/books。git 管理外）", no_args_is_help=True)
autostart_app = typer.Typer(help="PC の起動時（ログイン時）に裏で起動する設定（画面の「設定」と同じ）", no_args_is_help=True)
app.add_typer(items_app, name="items")
app.add_typer(lexicon_app, name="lexicon")
app.add_typer(book_app, name="book")
app.add_typer(autostart_app, name="autostart")


def _print_json(data: object) -> None:
    typer.echo(json.dumps(data, ensure_ascii=False, indent=2, default=str))


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", help="スマホから使うときは 0.0.0.0（同じ LAN / Tailscale 内のみで）"),
    port: int = 8000,
    reload: bool = False,
    open_browser: bool = typer.Option(False, "--open/--no-open", help="起動できたらブラウザで開く"),
    background: bool = typer.Option(
        False, "--background", help="PC の起動時用: ブラウザを開かず、ログを var/server.log に書く"
    ),
) -> None:
    """Web アプリを起動する。"""
    import uvicorn

    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}/"
    if _is_running(url):
        # 2 回起動したとき（start.bat をもう一度押したとき、PC の起動時に裏で起動済みのときなど）は、動いている方を開くだけにする
        if not background:
            typer.echo(f"TOEIC Trainer はすでに起動しています: {url}")
            if open_browser:
                _open_when_ready(url)
        return
    log_config = _log_to_file() if background else uvicorn.config.LOGGING_CONFIG
    from toeic import netcheck

    if reason := netcheck.problem(host, port):
        # セキュリティソフトに止められた・ポートが使われているときは、長いエラーではなく対処を出す
        typer.echo(reason, err=True)
        raise typer.Exit(1)
    if background:
        typer.echo(f"TOEIC Trainer を裏で起動します: {url}")
    else:
        typer.echo(f"TOEIC Trainer を起動します: {url} （終了するときはこのウィンドウで Ctrl+C）")
        _sync_autostart(host, port)
    if open_browser and not background:
        import threading

        threading.Thread(target=_open_when_ready, args=(url,), daemon=True).start()
    if reload:
        uvicorn.run("toeic.web.app:app", host=host, port=port, reload=True)
        return
    from toeic.web.app import app as web

    server = uvicorn.Server(uvicorn.Config(web, host=host, port=port, log_config=log_config, access_log=not background))
    # 画面の「設定」から、PC の起動時の登録（このホスト・ポートで）と終了ができるようにする
    web.state.serve = {"host": host, "port": port}
    web.state.shutdown = lambda: setattr(server, "should_exit", True)
    server.run()


def _log_to_file() -> dict:
    """裏で動くとき（画面がないとき）の出力先を var/server.log にする。1 MB を超えたら 1 世代だけ残す。"""
    import copy

    from uvicorn.config import LOGGING_CONFIG

    log = config.VAR_DIR / "server.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    if log.exists() and log.stat().st_size > 1_000_000:
        log.replace(log.with_name("server.log.1"))
    # プロセスが終わるまで開いたままにする
    stream = log.open("a", encoding="utf-8", buffering=1)  # noqa: SIM115
    sys.stdout = sys.stderr = stream
    cfg = copy.deepcopy(LOGGING_CONFIG)
    for fmt in cfg["formatters"].values():
        fmt["fmt"] = "%(asctime)s " + fmt["fmt"]
        fmt["datefmt"] = "%Y-%m-%d %H:%M:%S"
        fmt["use_colors"] = False
    return cfg


def _sync_autostart(host: str, port: int) -> None:
    """PC の起動時に起動する登録が、更新前の古いフォルダーなどを指していたら、いま起動したものに切り替える。"""
    from toeic import autostart

    try:
        if autostart.sync(host, port):
            typer.echo("PC の起動時に起動する設定を、このフォルダーに切り替えました")
    except Exception as e:  # 登録を直せなくても起動は続ける
        typer.echo(f"PC の起動時に起動する設定を確認できませんでした: {e}", err=True)


def _is_running(url: str) -> bool:
    import urllib.request

    try:
        with urllib.request.urlopen(url, timeout=1) as r:
            return "TOEIC Trainer" in r.read(4096).decode("utf-8", "replace")
    except OSError:
        return False


def _open_when_ready(url: str, timeout: float = 60) -> None:
    """サーバが応答するまで待ってからブラウザで開く（画面のない環境では何もしない）。"""
    import time
    import webbrowser

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if _is_running(url):
            webbrowser.open(url)
            return
        time.sleep(0.3)


@app.command("import-open-data")
def import_open_data(force: bool = typer.Option(False, help="ダウンロード済みでも取り直す")) -> None:
    """TSL / NGSL / NAWL / EJDict を取得して content/lexicon/*.jsonl を作る（自作の語リスト sources/*.tsv も）。"""
    from toeic.content import opendata

    opendata.fetch_all(force=force)
    report = opendata.import_open_data()
    for deck, r in report.items():
        line = f"{deck}: {r['words']} 語（英和辞書に無く除外: {len(r['missing_gloss'])} 語）"
        if r.get("skipped"):
            line += f"（ほかのデッキにあるので除外: {', '.join(r['skipped'])}）"
        typer.echo(line)


@app.command()
def validate() -> None:
    """教材全体の整合性をチェックする（CI でも実行）。"""
    content = load_content()
    errors = validate_content(content)
    typer.echo(
        f"語彙 {len(content.lexemes)} 語 / KC {len(content.kcs)} / 問題 {len(content.items)} 問 / 書籍 {len(content.books)} 冊"
    )
    for e in errors:
        typer.echo(f"  ✗ {e}", err=True)
    if errors:
        raise typer.Exit(1)
    typer.echo("OK")


@app.command()
def rebuild() -> None:
    """解答ログ（attempts）から学習状態を作り直す。"""
    from toeic.engine.apply import rebuild as do_rebuild

    conn = store.connect()
    n = do_rebuild(conn, load_content(), store.get_settings(conn))
    typer.echo(f"{n} 件の解答から作り直しました")


@app.command("gen-plan")
def gen_plan(as_json: bool = typer.Option(True, "--json/--text"), max_kcs: int = 6) -> None:
    """何をどれだけ生成すべきか（弱点・未出題の在庫から計算）。"""
    conn = store.connect()
    plan = pipeline.generation_plan(conn, load_content(), store.get_settings(conn), max_kcs=max_kcs)
    if as_json:
        _print_json(plan)
        return
    for g in plan["grammar"]:
        typer.echo(f"{g['kc']:32s} {g['name']}  未出題 {g['unseen']} / 不足 {g['need']}  習熟 {g['mastery']}")
    typer.echo(f"例文問題が必要な語: {len(plan['vocab_cloze'])} / 補強待ちの語: {plan['enrich_pending']}")


@app.command("batch-id")
def batch_id(slug: str) -> None:
    """生成バッチの id を発行し、作業ディレクトリ var/gen/<batch>/ を作る。"""
    b = pipeline.new_batch_id(slug)
    (config.GEN_DIR / b).mkdir(parents=True, exist_ok=True)
    typer.echo(b)


# --------------------------------------------------------------------------- items


@items_app.command("check")
def items_check(path: Path) -> None:
    """下書き（JSONL）の形式・参照・重複をチェックする。"""
    report = pipeline.check_items(load_content(), path)
    _print_json(report)
    if not report["ok"]:
        raise typer.Exit(1)


@items_app.command("blind")
def items_blind(path: Path, out: Path) -> None:
    """正解と解説を伏せた検証用ファイルを作る。"""
    n = pipeline.blind_items(path, out)
    typer.echo(f"{n} 問を {out} に書き出しました")


@items_app.command("reconcile")
def items_reconcile(draft: Path, verdict: Path, batch: str) -> None:
    """検証結果と照合し、合格した問題だけを content/items/ に追加する。"""
    report = pipeline.reconcile_items(load_content(), draft, verdict, batch)
    _print_json(
        {
            "accepted": len(report["accepted"]),
            "rejected": len(report["rejected"]),
            "rejected_reasons": [r["reason"] for r in report["rejected"]],
            "rejected_file": report["rejected_file"],
            "files": sorted({a["file"] for a in report["accepted"]}),
        }
    )


@items_app.command("flagged")
def items_flagged() -> None:
    """Web で「この問題おかしい」と報告された問題。"""
    _print_json(pipeline.flagged_report(store.connect(), load_content()))


@items_app.command("set-status")
def items_set_status(item_id: str, status: str = typer.Argument(..., help="approved | retired | flagged")) -> None:
    """問題の status を変える（報告も解決済みにする）。"""
    if status not in ("approved", "retired", "flagged", "draft"):
        raise typer.BadParameter(status)
    path = pipeline.set_item_status(store.connect(), load_content(), item_id, status)
    typer.echo(f"{item_id} → {status}（{path}）")


# --------------------------------------------------------------------------- lexicon


@lexicon_app.command("pending")
def lexicon_pending(
    limit: int = 50, deck: str | None = typer.Option(None, help="このデッキの語だけ（例: ai, nawl）")
) -> None:
    """補強が必要な語（学習中の語 → これから出す語の順）。"""
    conn = store.connect()
    _print_json(pipeline.pending_enrich(conn, load_content(), store.get_settings(conn), limit=limit, deck=deck))


@lexicon_app.command("check")
def lexicon_check(path: Path) -> None:
    report = pipeline.check_enrich(load_content(), path)
    _print_json(report)
    if not report["ok"]:
        raise typer.Exit(1)


@lexicon_app.command("apply")
def lexicon_apply(path: Path, batch: str) -> None:
    """チェック済みの補強を content/lexicon/enrich/<batch>.jsonl に保存する。"""
    report = pipeline.check_enrich(load_content(), path)
    if not report["ok"]:
        _print_json(report)
        raise typer.Exit(1)
    dest = pipeline.apply_enrich(path, batch)
    typer.echo(f"{report['count']} 語を {dest} に保存しました")


# --------------------------------------------------------------------------- book


@book_app.command("init")
def book_init(book_id: str, title: str = typer.Option(..., help="書名")) -> None:
    """自分の本の語リストのひな形を作る（var/books/<id>/。git には入らない）。"""
    d = config.VAR_DIR / "books" / book_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "book.yaml").write_text(yaml.safe_dump({"id": book_id, "title": title}, allow_unicode=True), encoding="utf-8")
    words = d / "words.tsv"
    if not words.exists():
        words.write_text(
            "# 本の番号・見出し語・意味などをタブ区切りで入力（ja が空なら `toeic book fill` で英和辞書から補完）\n"
            "no\tlemma\tja\tpos\tlevel\tphrase\tphrase_ja\n",
            encoding="utf-8",
        )
    typer.echo(f"{d} を作りました。words.tsv に入力してください")


@book_app.command("fill")
def book_fill(book_id: str) -> None:
    """既存の語彙に無い語の、空欄の意味・品詞を英和辞書（EJDict）から補完する。

    既存の語彙にある語は空欄のままにする（補強済みの意味が使われる）。本の意味を使いたい語だけ ja を手で書く。
    """
    from toeic.content import opendata
    from toeic.models import lexeme_id

    path = config.VAR_DIR / "books" / book_id / "words.tsv"
    lines = path.read_text(encoding="utf-8").splitlines()
    comments = [ln for ln in lines if ln.lstrip().startswith("#")]
    body = [ln for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
    reader = csv.DictReader(body, delimiter="\t")
    fields = reader.fieldnames or ["no", "lemma", "ja", "pos"]
    rows = list(reader)
    ej = opendata.load_ejdict()
    content = load_content()
    filled, known, missing = 0, 0, []
    for r in rows:
        lemma = (r.get("lemma") or "").strip()
        if not lemma:
            continue
        if lexeme_id(lemma) in content.lexemes:
            known += 1
            continue
        raw = ej.get(lemma.lower(), "")
        if not (r.get("ja") or "").strip():
            if not raw:
                missing.append(lemma)
                continue
            r["ja"] = opendata.short_gloss(raw)
            filled += 1
        if not (r.get("pos") or "").strip():
            r["pos"] = opendata.guess_pos(lemma, [], raw)
    with path.open("w", encoding="utf-8", newline="") as f:
        for c in comments:
            f.write(c + "\n")
        w = csv.DictWriter(f, fieldnames=fields, delimiter="\t", lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    typer.echo(f"{filled} 語の意味を補完しました（既存の語彙にある {known} 語はそのまま）: {path}")
    if missing:
        typer.echo(f"英和辞書に無い語（ja を手で入力してください）: {', '.join(missing)}")


@app.command()
def stats() -> None:
    """学習状況の要約。"""
    from toeic.web.views import dashboard_data

    conn = store.connect()
    data = dashboard_data(conn, load_content(), store.get_settings(conn), config.utcnow())
    _print_json({k: v for k, v in data.items() if k not in ("kc_rows",)})


@autostart_app.command("status")
def autostart_status(host: str = "127.0.0.1", port: int = 8000) -> None:
    """登録の状態を表示する。"""
    from toeic import autostart

    st = autostart.status(host, port)
    if not st.supported:
        typer.echo(f"この環境では使えません: {st.reason}")
        return
    state = "オン" if st.enabled else "オフ"
    if st.enabled and not st.current:
        state += "（別のフォルダーまたはポートで登録されています）"
    typer.echo(f"PC の起動時に起動: {state}\n登録先: {st.where}\nコマンド: {st.command}")


@autostart_app.command("on")
def autostart_on(host: str = "127.0.0.1", port: int = 8000) -> None:
    """PC の起動時に起動するように登録する。"""
    from toeic import autostart

    autostart.enable(host, port)
    typer.echo(f"登録しました（{autostart.status(host, port).where}）")


@autostart_app.command("off")
def autostart_off() -> None:
    """登録を外す（いま動いているアプリは止めない）。"""
    from toeic import autostart

    autostart.disable()
    typer.echo("登録を外しました")


def main(argv: list[str] | None = None) -> None:  # pragma: no cover
    app(argv)
