"""聞く教材：長文（連続ドラマ・短い話・ラジオ・自分で貼った英文）と、くり返し聞く言い回し。

採点しない。聞き終えた回数だけを plays に残し、次にどれを聞くかの目安にする。
音声が手元に無い行（自分の英文は常に）は url を None にして返し、ブラウザの音声合成で読む。
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from typing import Any

from toeic import audio
from toeic.config import study_day
from toeic.content.loader import Content
from toeic.engine.common import iso
from toeic.models import ACCENT_JA, PASSAGE_KIND_JA, SCENE_JA, Passage

MY_PREFIX = "my-"
MAX_TITLE, MAX_BODY = 100, 30_000
MAX_CHUNK = 220  # ブラウザの音声合成は長い文を途中で止めることがあるので、この長さを超えたら読点で分ける
_ABBR = re.compile(r"(?:\b(?:Mr|Mrs|Ms|Dr|Prof|St|vs|etc|e\.g|i\.e|No|Fig|Eq|Inc|Ltd|Co|Jr|Sr|al)|\b[A-Z])\.$")
_END = re.compile(r"[.!?][\"'”’)\]]*\s+(?=[\"'“‘(\[]?[A-Z0-9])")


def split_sentences(body: str) -> list[tuple[str, bool]]:
    """英文を文ごとに分ける。(文, 段落の先頭か) の並び。"""
    out: list[tuple[str, bool]] = []
    for para in re.split(r"\n\s*\n", body.replace("\r\n", "\n")):
        text = " ".join(para.split())
        if not text:
            continue
        sentences, start = [], 0
        for m in _END.finditer(text):
            if _ABBR.search(text[start : m.start() + 1]):
                continue
            sentences.append(text[start : m.end()].strip())
            start = m.end()
        sentences.append(text[start:].strip())
        chunks = [c for s in sentences if s for c in _split_long(s)]
        out += [(c, i == 0) for i, c in enumerate(chunks)]
    return out


def _split_long(s: str) -> list[str]:
    if len(s) <= MAX_CHUNK:
        return [s]
    cuts = [m.end() for m in re.finditer(r"[,;:—]\s", s[:MAX_CHUNK])] or [m.end() for m in re.finditer(r"\s", s[:MAX_CHUNK])]
    cut = cuts[-1] if cuts else MAX_CHUNK
    return [s[:cut].strip(), *_split_long(s[cut:].strip())]


# --------------------------------------------------------------------------- 聞いた記録


def play_counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {r[0]: r[1] for r in conn.execute("SELECT ref, COUNT(*) FROM plays GROUP BY ref")}


def _my_id(ref: str) -> int | None:
    n = ref.removeprefix(MY_PREFIX)
    return int(n) if ref.startswith(MY_PREFIX) and n.isdigit() else None


def log_play(conn: sqlite3.Connection, content: Content, ref: str, now: datetime) -> int:
    """最後まで聞いたことを記録し、これまでの回数を返す。"""
    if ref not in content.passages and ref not in content.phrases and my_text(conn, ref) is None:
        raise LookupError("この教材はありません")
    conn.execute("INSERT INTO plays(at, study_day, ref) VALUES(?, ?, ?)", (iso(now), study_day(now), ref))
    conn.commit()
    return conn.execute("SELECT COUNT(*) FROM plays WHERE ref=?", (ref,)).fetchone()[0]


# --------------------------------------------------------------------------- 自分の英文


def my_text(conn: sqlite3.Connection, ref: str) -> sqlite3.Row | None:
    n = _my_id(ref)
    return None if n is None else conn.execute("SELECT * FROM my_texts WHERE id=?", (n,)).fetchone()


def add_text(conn: sqlite3.Connection, title: str, body: str, now: datetime) -> str:
    body = body.strip()
    if not re.search(r"[A-Za-z]{2}", body):
        raise ValueError("英文を貼り付けてください")
    if len(body) > MAX_BODY:
        raise ValueError(f"長すぎます（{len(body):,} 文字）。{MAX_BODY:,} 文字までに分けてください")
    title = " ".join(title.split())[:MAX_TITLE] or split_sentences(body)[0][0][:60]
    cur = conn.execute("INSERT INTO my_texts(at, title, body) VALUES(?, ?, ?)", (iso(now), title, body))
    conn.commit()
    return f"{MY_PREFIX}{cur.lastrowid}"


def delete_text(conn: sqlite3.Connection, ref: str) -> None:
    if my_text(conn, ref) is None:
        raise LookupError("この英文はありません")
    conn.execute("DELETE FROM my_texts WHERE id=?", (_my_id(ref),))
    conn.execute("DELETE FROM plays WHERE ref=?", (ref,))
    conn.commit()


# --------------------------------------------------------------------------- 画面用のデータ


def _urls(content: Content, ref: str) -> list[str | None]:
    return [f"/audio/{c.key}{audio.AUDIO_EXT}" if audio.has_clip(c.key) else None for c in content.extra_clips.get(ref, [])]


def _minutes(content: Content, p: Passage) -> float:
    ms = [content.audio_manifest[c.key].ms if c.key in content.audio_manifest else None for c in content.extra_clips.get(p.id, [])]
    if ms and None not in ms:
        return sum(ms) / 60_000 + 0.5 * len(ms) / 60  # 行の間
    return sum(len(ln.text.split()) for ln in p.lines) / 145


def _passage_row(content: Content, p: Passage, counts: dict[str, int]) -> dict[str, Any]:
    return {
        "id": p.id, "title": p.title, "title_ja": p.title_ja, "blurb": p.blurb_ja, "episode": p.episode,
        "minutes": max(1, round(_minutes(content, p))), "plays": counts.get(p.id, 0),
    }


def index(conn: sqlite3.Connection, content: Content) -> dict[str, Any]:
    """長文の一覧：連続ものはシリーズごと、ほかは種類ごと。最後に自分の英文。"""
    counts = play_counts(conn)
    groups: dict[str, list[Passage]] = {}
    for p in content.passages.values():
        if p.status == "approved":
            groups.setdefault(p.series_ja or PASSAGE_KIND_JA[p.kind], []).append(p)
    mine = [
        {"id": f"{MY_PREFIX}{r['id']}", "title": r["title"], "words": len(r["body"].split()), "plays": counts.get(f"{MY_PREFIX}{r['id']}", 0)}
        for r in conn.execute("SELECT * FROM my_texts ORDER BY id DESC")
    ]
    ordered = sorted(groups.items(), key=lambda g: g[1][0].series is None)  # 連続ものを先に
    return {
        "groups": [
            {"name": name, "series": ps[0].series is not None,
             "rows": [_passage_row(content, p, counts) for p in sorted(ps, key=lambda p: p.episode or 0)]}
            for name, ps in ordered
        ],
        "mine": mine,
        "download": download_info(content),
    }


def download_info(content: Content) -> dict[str, Any]:
    """長文・言い回しの音声のうち、音声パックから取り込めるもの。"""
    needed = {c.key for clips in content.extra_clips.values() for c in clips}
    packs = audio.missing_packs(needed, content.audio_manifest)
    return {"packs": sorted(packs), "bytes": sum(content.audio_packs[n].bytes for n in packs if n in content.audio_packs)}


def passage(conn: sqlite3.Connection, content: Content, ref: str) -> dict[str, Any]:
    """再生する長文 1 つ。"""
    counts = play_counts(conn)
    p = content.passages.get(ref)
    if p is not None and p.status == "approved":
        urls = _urls(content, ref) or [None] * len(p.lines)
        nxt = next((q for q in content.passages.values()
                    if p.series and q.series == p.series and q.episode == (p.episode or 0) + 1 and q.status == "approved"), None)
        many = len(p.speakers) > 1
        return {
            "id": ref, "title": p.title_ja, "title_en": p.title, "blurb": p.blurb_ja, "plays": counts.get(ref, 0),
            "series": p.series_ja, "episode": p.episode, "mine": False,
            "next": {"id": nxt.id, "title": nxt.title_ja, "episode": nxt.episode} if nxt else None,
            "cast": [f"{n}（{ACCENT_JA[sp.accent]}）" for n, sp in p.speakers.items()] if many else [],
            "lines": [
                {"text": ln.text, "ja": ln.ja, "who": ln.speaker if many else None, "url": u,
                 "head": i == 0 or p.lines[i - 1].speaker != ln.speaker}
                for i, (ln, u) in enumerate(zip(p.lines, urls, strict=True))
            ],
        }
    r = my_text(conn, ref)
    if r is None:
        raise LookupError("この長文はありません")
    return {
        "id": ref, "title": r["title"], "title_en": None, "blurb": None, "plays": counts.get(ref, 0), "series": None,
        "episode": None, "mine": True, "next": None, "cast": [],
        "lines": [{"text": t, "ja": None, "who": None, "url": None, "head": head} for t, head in split_sentences(r["body"])],
    }


def phrases(conn: sqlite3.Connection, content: Content) -> dict[str, Any]:
    """言い回しの一覧（場面の順）。"""
    counts = play_counts(conn)
    order = list(SCENE_JA)
    rows = []
    for p in sorted((p for p in content.phrases.values() if p.status == "approved"), key=lambda p: order.index(p.scene)):
        urls = _urls(content, p.id) or [None] * (1 + len(p.examples))
        rows.append({
            "id": p.id, "scene": p.scene, "phrase": p.phrase, "say": p.phrase_say or p.phrase, "ja": p.ja, "note": p.note_ja,
            "url": urls[0], "plays": counts.get(p.id, 0),
            "examples": [{"text": e.text, "hit": e.hit, "ja": e.ja, "url": u} for e, u in zip(p.examples, urls[1:], strict=True)],
        })
    used = {r["scene"] for r in rows}
    return {"scenes": [{"id": k, "name": v} for k, v in SCENE_JA.items() if k in used], "phrases": rows, "download": download_info(content)}
