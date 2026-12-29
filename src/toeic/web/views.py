"""画面用の集計（ホーム・学習状況・単語の詳細・教材の生成）。"""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import date, datetime, timedelta
from typing import Any

from toeic.config import TZ, study_day, study_day_start
from toeic.content.loader import Content
from toeic.engine import formats, listening, mastery, srs, vocab
from toeic.engine.common import humanize_interval, iso, parse_iso
from toeic.models import POS_JA

STATUS_JA = {
    "mastered": "習熟",
    "learning": "学習中",
    "ready": "着手可",
    "locked": "前提が未達",
    "no_items": "問題なし",
}
STATUS_MARK = {"mastered": "✓", "learning": "●", "ready": "○", "locked": "◌", "no_items": "—"}
STAGE_MARK = {"learning": "◔", "short": "◑", "mid": "◕", "mature": "●"}
INTRO_MODES = ("intro", "intro_known")


def _days(now: datetime, n: int) -> list[date]:
    today = date.fromisoformat(study_day(now))
    return [today - timedelta(days=n - 1 - i) for i in range(n)]


def _label(d: date) -> str:
    return f"{d.month}/{d.day}"


def local_time(at: str) -> str:
    t = parse_iso(at).astimezone(TZ)
    return f"{t.month}/{t.day} {t:%H:%M}"


def until(due: str | None, now: datetime) -> str:
    if not due:
        return "—"
    delta = parse_iso(due) - now
    return "今すぐ" if delta.total_seconds() <= 0 else humanize_interval(delta)


# --------------------------------------------------------------------------- グラフの部品


def nice_top(v: float) -> float:
    """目盛りの上端（1・2・5 × 10^k）。"""
    if v <= 0:
        return 1.0
    base = 10 ** math.floor(math.log10(v))
    for m in (1, 2, 2.5, 5, 10):
        if v <= m * base:
            return m * base
    return 10 * base


def _xy(i: int, n: int, v: float, top: float) -> tuple[float, float]:
    x = 50.0 if n <= 1 else 100.0 * i / (n - 1)
    return x, 100.0 - 100.0 * min(v, top) / top


def line_path(values: list[float | None], top: float) -> str:
    """0〜100 の座標系の折れ線（None は途切れさせる）。"""
    out, pen = [], False
    for i, v in enumerate(values):
        if v is None:
            pen = False
            continue
        x, y = _xy(i, len(values), v, top)
        out.append(f"{'L' if pen else 'M'}{x:.2f},{y:.2f}")
        pen = True
    return " ".join(out)


def stacked_areas(layers: list[list[float]], top: float) -> list[str]:
    """下から積み上げた面グラフの path（各層）。"""
    n = len(layers[0]) if layers else 0
    lower = [0.0] * n
    paths = []
    for layer in layers:
        upper = [lo + v for lo, v in zip(lower, layer, strict=True)]
        pts = [_xy(i, n, upper[i], top) for i in range(n)]
        back = [_xy(i, n, lower[i], top) for i in reversed(range(n))]
        d = "M" + " L".join(f"{x:.2f},{y:.2f}" for x, y in pts + back) + " Z"
        paths.append(d)
        lower = upper
    return paths


def ticks(top: float, steps: int = 4) -> list[dict[str, Any]]:
    return [
        {"pos": 100.0 * k / steps, "label": f"{top * k / steps:g}"}
        for k in range(steps + 1)
    ]


def x_labels(days: list[date], every: int = 7) -> list[dict[str, Any]]:
    n = len(days)
    out = []
    for i, d in enumerate(days):
        if i == n - 1 or (n - 1 - i) % every == 0:
            out.append({"pos": 50.0 if n <= 1 else 100.0 * i / (n - 1), "label": "今日" if i == n - 1 else _label(d)})
    return out


# --------------------------------------------------------------------------- 共通の集計


def _forecast(conn: sqlite3.Connection, settings: dict[str, Any], now: datetime, days: int = 7) -> list[dict[str, Any]]:
    start = study_day_start(now)
    out = []
    for i in range(days):
        end = start + timedelta(days=i + 1)
        lo = iso(start + timedelta(days=i)) if i > 0 else "0000"
        n = conn.execute(
            f"SELECT COUNT(*) FROM cards WHERE {vocab.active_cards(settings)} AND due>=? AND due<?", (lo, iso(end))
        ).fetchone()[0]
        d = date.fromisoformat(study_day(start + timedelta(days=i, hours=1)))
        out.append({"label": "今日" if i == 0 else _label(d), "value": n})
    return out


def _activity(conn: sqlite3.Connection, now: datetime, days: int = 30) -> list[dict[str, Any]]:
    ds = _days(now, days)
    rows = {
        r["study_day"]: r
        for r in conn.execute(
            """SELECT study_day,
                      SUM(CASE WHEN kind='vocab' AND mode NOT IN ('intro','intro_known') THEN 1 ELSE 0 END) AS v,
                      SUM(CASE WHEN kind='vocab' AND mode IN ('intro','intro_known') THEN 1 ELSE 0 END) AS new,
                      SUM(CASE WHEN kind='grammar' THEN 1 ELSE 0 END) AS g,
                      SUM(CASE WHEN kind='listening' THEN 1 ELSE 0 END) AS l,
                      SUM(CASE WHEN mode NOT IN ('intro','intro_known') THEN correct ELSE 0 END) AS c,
                      SUM(CASE WHEN mode NOT IN ('intro','intro_known') THEN 1 ELSE 0 END) AS n,
                      SUM(COALESCE(response_ms, 0)) AS ms
               FROM attempts WHERE study_day>=? GROUP BY study_day""",
            (ds[0].isoformat(),),
        )
    }
    out = []
    for i, d in enumerate(ds):
        r = rows.get(d.isoformat())
        n = r["n"] if r else 0
        out.append(
            {
                "label": _label(d),
                "show_label": (len(ds) - 1 - i) % 7 == 0 or i == len(ds) - 1,
                "vocab": r["v"] if r else 0,
                "new": r["new"] if r else 0,
                "grammar": r["g"] if r else 0,
                "listening": r["l"] if r else 0,
                "value": n,
                "minutes": round((r["ms"] or 0) / 60000) if r else 0,
                "accuracy": round(100 * r["c"] / n) if r and n else None,
            }
        )
    return out


def kc_rows(content: Content, states: dict[str, mastery.KCState]) -> list[dict[str, Any]]:
    views = mastery.kc_views(content, states)
    groups = []
    for cat in content.categories:
        rows = []
        for kc in content.kcs.values():
            if kc.category != cat.id:
                continue
            v = views[kc.id]
            rows.append(
                {
                    "id": kc.id,
                    "name": kc.name,
                    "p": v.p,
                    "pct": round(v.p * 100),
                    "n": v.n,
                    "status": v.status,
                    "status_ja": STATUS_JA[v.status],
                    "mark": STATUS_MARK[v.status],
                    "item_count": v.items_total,
                    "priority": v.priority,
                }
            )
        if rows:
            groups.append(
                {
                    "id": cat.id,
                    "name": cat.name,
                    "rows": rows,
                    "mastered": sum(1 for r in rows if r["status"] == "mastered"),
                    # 状態ごとの項目数（分野ごとの積み上げ棒に使う。0 の状態は除く）
                    "status_n": [
                        {"id": s, "name": name, "mark": STATUS_MARK[s], "n": n}
                        for s, name in STATUS_JA.items()
                        if (n := sum(1 for r in rows if r["status"] == s))
                    ],
                    # 平均はまだ解いていない項目（事前の推定値）を除く
                    "avg_pct": round(sum(r["pct"] for r in done) / len(done)) if (done := [r for r in rows if r["n"]]) else None,
                }
            )
    return groups


# --------------------------------------------------------------------------- ホーム


def dashboard_data(conn: sqlite3.Connection, content: Content, settings: dict[str, Any], now: datetime) -> dict[str, Any]:
    summary = vocab.day_summary(conn, content, settings, now)
    queue = vocab.sense_queue(content, settings)
    introduced = conn.execute("SELECT COUNT(*) FROM cards WHERE kind='vocab' AND facet='recognize'").fetchone()[0]
    mature = conn.execute(
        "SELECT COUNT(*) FROM cards WHERE kind='vocab' AND facet='recognize' AND state=2 AND stability>=?",
        (srs.MATURE_DAYS,),
    ).fetchone()[0]
    week_ago = (date.fromisoformat(study_day(now)) - timedelta(days=6)).isoformat()
    acc = conn.execute(
        """SELECT kind, SUM(correct) AS c, COUNT(*) AS n FROM attempts
           WHERE study_day>=? AND mode NOT IN ('intro','intro_known') GROUP BY kind""",
        (week_ago,),
    ).fetchall()
    accuracy = {r["kind"]: round(100 * r["c"] / r["n"]) for r in acc if r["n"]}

    states = mastery.load_kc_states(conn)
    views = mastery.kc_views(content, states)
    frontier = sorted((v for v in views.values() if v.priority > 0), key=lambda v: -v.priority)[:5]
    kc_due = conn.execute("SELECT COUNT(*) FROM cards WHERE kind='kc' AND ref LIKE 'g.%' AND due<=?", (iso(now),)).fetchone()[0]
    forecast = _forecast(conn, settings, now)
    stage_counts = dict.fromkeys(srs.STAGE_JA, 0)
    for r in conn.execute("SELECT state, stability FROM cards WHERE kind='vocab' AND facet='recognize'"):
        stage_counts[srs.stage_of(r["state"], r["stability"])] += 1
    activity = _activity(conn, now, 14)
    act_top = nice_top(max([a["value"] for a in activity] + [1]))
    status_n: dict[str, int] = {}
    for v in views.values():
        status_n[v.status] = status_n.get(v.status, 0) + 1
    return {
        "vocab": {
            **summary,
            "deck_total": len(queue),
            "introduced": introduced,
            "mature": mature,
            "accuracy": accuracy.get("vocab"),
        },
        "grammar": {
            "kcs": len(content.kcs),
            "mastered": sum(1 for v in views.values() if v.mastered),
            "practiced": sum(1 for v in views.values() if v.n > 0),
            "item_count": len(content.approved_items()),
            "predicted": round(100 * mastery.predicted_part5_grammar(content, states)),
            "focus": [{"id": v.kc_id, "name": content.kcs[v.kc_id].name, "pct": round(v.p * 100)} for v in frontier],
            "kc_due": kc_due,
            "accuracy": accuracy.get("grammar"),
            "kcs_without_items": sum(1 for v in views.values() if v.items_total == 0),
            "status": [
                {"id": s, "name": name, "mark": STATUS_MARK[s], "n": status_n[s]} for s, name in STATUS_JA.items() if status_n.get(s)
            ],
        },
        "listening": listening.summary(conn, content, settings),
        "forecast": forecast,
        "forecast_max": max([f["value"] for f in forecast] + [1]),
        # 以下はクリックで開く詳細用
        "stages": [
            {"id": k, "name": name, "desc": desc, "mark": STAGE_MARK[k], "n": stage_counts[k]} for k, name, desc in srs.STAGES
        ],
        "formats": _format_stats(conn, week_ago),
        "kc_groups": kc_rows(content, states),
        "activity": activity,
        "activity_top": act_top,
        "activity_ticks": ticks(act_top, 2),
    }


# --------------------------------------------------------------------------- 学習状況


def _stage_history(conn: sqlite3.Connection, days: list[date]) -> list[dict[str, int]]:
    """各日の終わりの時点で、学習した語（意味のカード）が各段階に何語あったか。"""
    intro_day: dict[str, str] = {}
    for r in conn.execute(
        "SELECT card_id, MIN(study_day) AS d FROM attempts WHERE kind='vocab' AND facet='recognize' GROUP BY card_id"
    ):
        intro_day[r["card_id"]] = r["d"]
    logs = conn.execute(
        "SELECT card_id, study_day, state, stability FROM card_log WHERE card_id LIKE '%|recognize' ORDER BY id"
    ).fetchall()
    current: dict[str, str] = {}
    out = []
    li = 0
    intros = sorted(intro_day.items(), key=lambda t: t[1])
    ii = 0
    for d in days:
        key = d.isoformat()
        while ii < len(intros) and intros[ii][1] <= key:
            current.setdefault(intros[ii][0], "learning")
            ii += 1
        while li < len(logs) and logs[li]["study_day"] <= key:
            r = logs[li]
            current[r["card_id"]] = srs.stage_of(r["state"], r["stability"])
            li += 1
        counts = dict.fromkeys(srs.STAGE_JA, 0)
        for st in current.values():
            counts[st] += 1
        out.append(counts)
    return out


def _grammar_history(conn: sqlite3.Connection, content: Content, days: list[date]) -> list[float | None]:
    """各日の終わりの時点の、Part 5 文法の予測正答率（%）。解き始める前の日は None。"""
    logs = conn.execute("SELECT kc_id, study_day, theta FROM kc_log WHERE kc_id LIKE 'g.%' ORDER BY id").fetchall()
    if not logs:
        return [None] * len(days)
    first = logs[0]["study_day"]
    theta: dict[str, float] = {}
    total_w = sum(kc.weight for kc in content.kcs.values()) or 1.0
    out: list[float | None] = []
    li = 0
    for d in days:
        key = d.isoformat()
        while li < len(logs) and logs[li]["study_day"] <= key:
            theta[logs[li]["kc_id"]] = logs[li]["theta"]
            li += 1
        if key < first:
            out.append(None)
            continue
        p = sum(kc.weight * mastery.sigmoid(theta.get(k, 0.0)) for k, kc in content.kcs.items()) / total_w
        out.append(round(100 * p, 1))
    return out


def _format_stats(conn: sqlite3.Connection, since: str) -> list[dict[str, Any]]:
    stats: dict[str, list[int]] = {}
    for r in conn.execute(
        """SELECT facet, payload, correct, response_ms FROM attempts
           WHERE kind='vocab' AND mode NOT IN ('intro','intro_known') AND study_day>=?""",
        (since,),
    ):
        fmt = formats.format_of(json.loads(r["payload"]), r["facet"])
        s = stats.setdefault(fmt, [0, 0, 0])
        s[0] += 1
        s[1] += r["correct"]
        s[2] += r["response_ms"] or 0
    out = []
    for fid, f in formats.FORMATS.items():
        n, c, ms = stats.get(fid, [0, 0, 0])
        out.append(
            {
                "id": fid,
                "name": f.name,
                "facet_ja": srs.FACET_JA[f.facet],
                "n": n,
                "pct": round(100 * c / n) if n else None,
                "sec": round(ms / n / 1000, 1) if n else None,
                "needs": f.needs,
            }
        )
    return out


def _streak(conn: sqlite3.Connection, now: datetime) -> int:
    days = {r[0] for r in conn.execute("SELECT DISTINCT study_day FROM attempts")}
    d = date.fromisoformat(study_day(now))
    if d.isoformat() not in days:
        d -= timedelta(days=1)
    n = 0
    while d.isoformat() in days:
        n += 1
        d -= timedelta(days=1)
    return n


def book_levels(conn: sqlite3.Connection, content: Content) -> list[dict[str, Any]]:
    """本ごと・レベルごとの、学習した語と定着した語の数（各語の第 1 語義で数える）。"""
    cards = {r["ref"]: r for r in conn.execute("SELECT ref, state, stability FROM cards WHERE kind='vocab' AND facet='recognize'")}
    out = []
    for book in content.books.values():
        deck = f"book:{book.id}"
        rows: dict[str, dict[str, Any]] = {lv: {"level": lv, "total": 0, "introduced": 0, "mature": 0} for lv in book.levels}
        for lx in content.lexemes.values():
            if deck not in lx.decks:
                continue
            lv = lx.level or "—"
            row = rows.setdefault(lv, {"level": lv, "total": 0, "introduced": 0, "mature": 0})
            row["total"] += 1
            card = cards.get(lx.senses[0].id)
            if card is not None:
                row["introduced"] += 1
                row["mature"] += int(srs.stage_of(card["state"], card["stability"]) == "mature")
        levels = [r for r in rows.values() if r["total"]]
        if levels:
            out.append({"title": book.title, "levels": levels})
    return out


def word_rows(
    conn: sqlite3.Connection,
    content: Content,
    settings: dict[str, Any],
    now: datetime,
    q: str = "",
    status: str = "all",
    limit: int = 300,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """単語一覧。返り値は (行, 段階ごとの語数)。"""
    sched = srs.make_scheduler(settings["desired_retention"])
    by_sense: dict[str, dict[str, sqlite3.Row]] = {}
    for r in conn.execute(f"SELECT * FROM cards WHERE {vocab.active_cards(settings)}"):
        by_sense.setdefault(r["ref"], {})[r["facet"]] = r
    acc = {
        r["sense"]: (r["n"], r["c"])
        for r in conn.execute(
            """SELECT substr(card_id, 1, instr(card_id, '|') - 1) AS sense, COUNT(*) AS n, SUM(correct) AS c
               FROM attempts WHERE kind='vocab' AND mode NOT IN ('intro','intro_known') GROUP BY sense"""
        )
    }
    ql = q.strip().lower()
    if ql:
        sids = [
            sid
            for sid, (lx, s) in content.senses.items()
            if ql in lx.lemma.lower() or ql in s.ja
        ]
    else:
        sids = [sid for sid in by_sense if sid in content.senses]

    rows, counts = [], {"all": 0, **dict.fromkeys(srs.STAGE_JA, 0), "weak": 0}
    for sid in sids:
        lx, s = content.senses[sid]
        facets = by_sense.get(sid, {})
        rec = facets.get("recognize")
        n, c = acc.get(sid, (0, 0))
        if rec is not None:
            r = srs.retrievability(sched, rec["fsrs"], now)
            stage = srs.stage_of(rec["state"], rec["stability"])
            lapses = sum(f["lapses"] for f in facets.values())
            due = min(f["due"] for f in facets.values())
            weak = lapses >= 2 or (r is not None and r < 0.75) or (n >= 3 and c / n < 0.6)
        else:
            r, stage, lapses, due, weak = None, None, 0, None, False
        row = {
            "sense": sid,
            "lemma": lx.lemma,
            "pos": POS_JA.get(lx.pos, ""),
            "ja": s.ja,
            "stage": stage,
            "stage_ja": srs.STAGE_JA.get(stage or "", "未学習"),
            "stage_mark": STAGE_MARK.get(stage or "", "—"),
            "recall_pct": round(100 * r) if r is not None else None,
            "stability": round(rec["stability"], 1) if rec is not None and rec["stability"] else None,
            "due": until(due, now) if due else "—",
            "lapses": lapses,
            "n": n,
            "acc": round(100 * c / n) if n else None,
            "facets": [srs.FACET_JA[f] for f in srs.FACETS if f in facets],
            "weak": weak,
            "enriched": lx.enriched,
        }
        if stage:
            counts["all"] += 1
            counts[stage] += 1
            counts["weak"] += int(weak)
        if status == "weak" and not weak:
            continue
        if status in srs.STAGE_JA and stage != status:
            continue
        rows.append(row)
    if ql:
        rows.sort(key=lambda r: (r["stage"] is None, r["lemma"].lower() != ql, r["lemma"].lower()))
    else:
        rows.sort(key=lambda r: (r["recall_pct"] if r["recall_pct"] is not None else -1, -r["lapses"]))
    return rows[:limit], counts


WORDS_SHOWN = 50  # 単語一覧に最初に出す行数（「すべて表示」で全部）


def progress_data(
    conn: sqlite3.Connection,
    content: Content,
    settings: dict[str, Any],
    now: datetime,
    q: str = "",
    status: str = "all",
    days: int = 30,
    show_all: bool = False,
) -> dict[str, Any]:
    ds = _days(now, days)
    sched = srs.make_scheduler(settings["desired_retention"])

    # ---- 概要
    queue = vocab.sense_queue(content, settings)
    rec_cards = conn.execute("SELECT fsrs, state, stability FROM cards WHERE kind='vocab' AND facet='recognize'").fetchall()
    rs = [r for r in (srs.retrievability(sched, c["fsrs"], now) for c in rec_cards) if r is not None]
    totals = conn.execute(
        "SELECT COUNT(*) AS n, SUM(COALESCE(response_ms, 0)) AS ms FROM attempts WHERE mode NOT IN ('intro','intro_known')"
    ).fetchone()
    states = mastery.load_kc_states(conn)
    views = mastery.kc_views(content, states)

    # ---- 推移
    stage_hist = _stage_history(conn, ds)
    stage_keys = list(srs.STAGE_JA)
    layers = [[h[k] for h in stage_hist] for k in stage_keys]
    stage_top = nice_top(max([sum(h.values()) for h in stage_hist] + [1]))
    grammar_hist = _grammar_history(conn, content, ds)
    activity = _activity(conn, now, days)
    act_top = nice_top(max([a["value"] for a in activity] + [1]))

    words, counts = word_rows(conn, content, settings, now, q=q, status=status, limit=100_000)
    words_total = len(words)
    words = words if show_all else words[:WORDS_SHOWN]
    weak = [w for w in word_rows(conn, content, settings, now, status="weak", limit=8)[0]]

    groups = kc_rows(content, states)
    lsum = listening.summary(conn, content, settings)
    return {
        "listening": lsum,
        "overview": {
            "introduced": len(rec_cards),
            "deck_total": len(queue),
            "mature": sum(1 for c in rec_cards if srs.stage_of(c["state"], c["stability"]) == "mature"),
            "recall_pct": round(100 * sum(rs) / len(rs)) if rs else None,
            "kcs": len(content.kcs),
            "kc_mastered": sum(1 for v in views.values() if v.mastered),
            "kc_practiced": sum(1 for v in views.values() if v.n > 0),
            "predicted": round(100 * mastery.predicted_part5_grammar(content, states)),
            "answers": totals["n"] or 0,
            "minutes": round((totals["ms"] or 0) / 60000),
            "streak": _streak(conn, now),
        },
        "stages": {
            "keys": [{"id": k, "name": srs.STAGE_JA[k], "desc": d, "mark": STAGE_MARK[k]} for k, _, d in srs.STAGES],
            "counts": counts,
            "paths": stacked_areas(layers, stage_top),
            "ticks": ticks(stage_top),
            "xlabels": x_labels(ds),
            "days": [
                {"label": _label(d), **h, "total": sum(h.values())} for d, h in zip(ds, stage_hist, strict=True)
            ],
            "last": stage_hist[-1] if stage_hist else {},
        },
        "grammar_trend": {
            "path": line_path(grammar_hist, 100),
            "ticks": ticks(100),
            "xlabels": x_labels(ds),
            "days": [{"label": _label(d), "value": v} for d, v in zip(ds, grammar_hist, strict=True)],
            "last": next((v for v in reversed(grammar_hist) if v is not None), None),
        },
        "activity": activity,
        "activity_top": act_top,
        "activity_ticks": ticks(act_top, 2),
        "formats": _format_stats(conn, ds[0].isoformat()),
        "books": book_levels(conn, content),
        "words": words,
        "words_total": words_total,
        "show_all": show_all,
        "weak": weak,
        "q": q,
        "status": status,
        "kc_groups": groups,
    }


def word_detail(
    conn: sqlite3.Connection, content: Content, settings: dict[str, Any], sense_id: str, now: datetime
) -> dict[str, Any]:
    sched = srs.make_scheduler(settings["desired_retention"])
    lx, sense = content.senses[sense_id]
    cards = {r["facet"]: r for r in conn.execute("SELECT * FROM cards WHERE kind='vocab' AND ref=?", (sense_id,))}
    facets = []
    for f in srs.FACETS:
        r = cards.get(f)
        rv = srs.retrievability(sched, r["fsrs"], now) if r is not None else None
        facets.append(
            {
                "id": f,
                "name": srs.FACET_JA[f],
                "desc": srs.FACET_DESC[f],
                "open": r is not None,
                "stage_ja": srs.STAGE_JA[srs.stage_of(r["state"], r["stability"])] if r is not None else "未解放",
                "recall_pct": round(100 * rv) if rv is not None else None,
                "stability": round(r["stability"], 1) if r is not None and r["stability"] else None,
                "due": until(r["due"], now) if r is not None else "—",
                "reps": r["reps"] if r is not None else 0,
                "lapses": r["lapses"] if r is not None else 0,
            }
        )
    history = []
    for r in conn.execute(
        "SELECT * FROM attempts WHERE kind='vocab' AND card_id LIKE ? ORDER BY id DESC LIMIT 60", (sense_id + "|%",)
    ):
        payload = json.loads(r["payload"])
        if r["mode"] in INTRO_MODES:
            fmt_name, result = "新出", "既知" if r["mode"] == "intro_known" else "覚える"
        else:
            fmt_name = formats.format_name(formats.format_of(payload, r["facet"]))
            result = "○" if r["correct"] else "×"
        history.append(
            {
                "at": local_time(r["at"]),
                "facet": srs.FACET_JA.get(r["facet"] or "", ""),
                "format": fmt_name,
                "result": result,
                "correct": bool(r["correct"]),
                "chosen": r["chosen"],
                "sec": round(r["response_ms"] / 1000, 1) if r["response_ms"] else None,
                "hinted": bool(r["hinted"]),
            }
        )
    mat = formats.material(content, sense_id)
    return {
        "sense_id": sense_id,
        "info": vocab._lexeme_info(content, sense_id),
        "enriched": lx.enriched,
        "facets": facets,
        "history": history,
        "material": mat,
        "formats": [
            {"name": f.name, "facet_ja": srs.FACET_JA[f.facet], "ok": set(f.needs) - {"audio"} <= mat}
            for f in formats.FORMATS.values()
        ],
    }


# --------------------------------------------------------------------------- 教材の生成


def generation_status(conn: sqlite3.Connection, content: Content, settings: dict[str, Any]) -> dict[str, Any]:
    """教材の現状と、各スキルを実行したら何が作られるか。"""
    from toeic import pipeline

    plan = pipeline.generation_plan(conn, content, settings, max_kcs=len(content.kcs))
    next_kcs = plan["grammar"][: pipeline.PLAN_MAX_KCS]
    next_ids = {g["kc"]: min(g["need"], pipeline.PER_KC_DEFAULT) for g in next_kcs}
    rank = {g["kc"]: i + 1 for i, g in enumerate(plan["grammar"])}
    attempted = {r[0] for r in conn.execute("SELECT DISTINCT item_id FROM attempts WHERE item_id IS NOT NULL")}
    states = mastery.load_kc_states(conn)
    views = mastery.kc_views(content, states)

    kc_groups = []
    for cat in content.categories:
        rows = []
        for kc in content.kcs.values():
            if kc.category != cat.id:
                continue
            items = content.items_by_kc.get(kc.id, [])
            unseen = sum(1 for i in items if i not in attempted)
            v = views[kc.id]
            rows.append(
                {
                    "id": kc.id,
                    "name": kc.name,
                    "total": len(items),
                    "unseen": unseen,
                    "need": max(0, pipeline.POOL_TARGET - unseen),
                    "pct": round(100 * v.p),
                    "n": v.n,
                    "status": v.status,
                    "status_ja": STATUS_JA[v.status],
                    "mark": STATUS_MARK[v.status],
                    "rank": rank.get(kc.id),
                    "next": next_ids.get(kc.id, 0),
                    # 未出題の問題が目標（POOL_TARGET）に対してどれだけあるか（帯の長さ）
                    "fill": min(100, round(100 * unseen / pipeline.POOL_TARGET)),
                }
            )
        if rows:
            kc_groups.append(
                {
                    "name": cat.name,
                    "rows": rows,
                    "total": sum(r["total"] for r in rows),
                    "needing": sum(1 for r in rows if r["need"]),
                }
            )

    # 単語
    introduced = [r[0] for r in conn.execute("SELECT DISTINCT ref FROM cards WHERE kind='vocab' AND facet='recognize'")]
    introduced = [s for s in introduced if s in content.senses]
    intro_lex = {content.senses[s][0].id for s in introduced}
    mats = {s: formats.material(content, s) for s in introduced}
    pending = pipeline.pending_enrich(conn, content, settings, limit=pipeline.ENRICH_DEFAULT)
    learning_unenriched = sum(1 for lid in intro_lex if not content.lexemes[lid].enriched)
    n_intro = len(introduced)
    fmt_rows = []
    for f in formats.FORMATS.values():
        need = set(f.needs) - {"audio"}
        ok = sum(1 for m in mats.values() if need <= m)
        fmt_rows.append(
            {
                "name": f.name,
                "facet_ja": srs.FACET_JA[f.facet],
                "ok": ok,
                "pct": round(100 * ok / n_intro) if n_intro else 0,
                "needs": "例文（/enrich-lexicon）" if "example" in need else "派生語と例文（/enrich-lexicon）" if "family" in need
                else "例文問題（/generate-items cloze）" if "items" in need else "ブラウザの読み上げ" if "audio" in f.needs else "—",
            }
        )

    # 報告された問題
    flagged: dict[str, dict[str, Any]] = {}
    for r in conn.execute("SELECT item_id, at, note FROM item_flags WHERE resolved=0 ORDER BY id"):
        rec = content.items.get(r["item_id"])
        lrec = content.lsets.get(r["item_id"])
        stem = rec.item.stem if rec else ("［リスニング］" + lrec.set.lines[0].text) if lrec else "（教材から削除済み）"
        f = flagged.setdefault(r["item_id"], {"id": r["item_id"], "stem": stem, "notes": []})
        if r["note"]:
            f["notes"].append(r["note"])

    approved = content.approved_items()
    vocab_items = sum(1 for i in approved if i.type != "part5_grammar")
    grammar_items = len(approved) - vocab_items
    next_total = sum(next_ids.values())
    status = {
        "grammar": {
            "item_total": grammar_items,
            "kcs": len(content.kcs),
            "kcs_with_items": sum(1 for k in content.kcs if content.items_by_kc.get(k)),
            "kcs_needing": len(plan["grammar"]),
            "groups": kc_groups,
            "next": [{"id": g["kc"], "name": g["name"], "count": next_ids[g["kc"]]} for g in next_kcs],
            "next_total": next_total,
        },
        "vocab": {
            "lexemes": len(content.lexemes),
            "enriched": sum(1 for lx in content.lexemes.values() if lx.enriched),
            "introduced": n_intro,
            "intro_lexemes": len(intro_lex),
            "learning_unenriched": learning_unenriched,
            "with_example": sum(1 for m in mats.values() if "example" in m),
            "with_family": sum(1 for m in mats.values() if "family" in m),
            "with_items": sum(1 for m in mats.values() if "items" in m),
            "enrich_pending": plan["enrich_pending"],
            "enrich_next": [p["lemma"] for p in pending],
            "enrich_next_learning": sum(1 for p in pending if p["learning"]),
            "cloze": plan["vocab_cloze"],
            "vocab_items": vocab_items,
            "formats": fmt_rows,
        },
        "flagged": list(flagged.values()),
        "listening": {
            "plan": pipeline.listening_plan(conn, content),
            "audio": listening.summary(conn, content, settings),
            "pool_target": pipeline.LISTEN_POOL_TARGET,
        },
        "constants": {
            "pool_target": pipeline.POOL_TARGET,
            "per_kc": pipeline.PER_KC_DEFAULT,
            "max_kcs": pipeline.PLAN_MAX_KCS,
            "enrich_default": pipeline.ENRICH_DEFAULT,
        },
    }
    status["todo"] = _recommendations(status)
    return status


def _recommendations(st: dict[str, Any]) -> list[dict[str, str]]:
    g, v, c = st["grammar"], st["vocab"], st["constants"]
    todo = []
    if st["flagged"]:
        todo.append(
            {
                "cmd": "/fix-flagged",
                "title": f"報告された問題 {len(st['flagged'])} 問を処理する",
                "why": "報告された問題は、処理するまで出題から外れています。",
                "result": "問題ごとに「問題なし」「解説だけ直す」「取り下げて作り直す」のどれかで処理されます。",
            }
        )
    if g["next"]:
        names = "、".join(n["name"] for n in g["next"][:3]) + (" など" if len(g["next"]) > 3 else "")
        missing = g["kcs"] - g["kcs_with_items"]
        why = f"まだ解いていない問題が {c['pool_target']} 問に満たない文法項目が {g['kcs_needing']} あります"
        why += f"（うち問題が 1 問も無い項目が {missing}）。" if missing else "。"
        todo.append(
            {
                "cmd": "/generate-items",
                "title": f"文法問題を約 {g['next_total']} 問作る",
                "why": why,
                "result": f"優先度の高い {len(g['next'])} 項目（{names}）に、1 項目あたり最大 {c['per_kc']} 問を追加します。"
                "検証に通らなかった問題は追加されないので、実際の数は少し減ることがあります。",
            }
        )
    if v["learning_unenriched"] or v["enrich_pending"]:
        todo.append(
            {
                "cmd": "/enrich-lexicon",
                "title": f"単語 {min(v['enrich_pending'], c['enrich_default'])} 語の意味と例文を補強する",
                "why": (
                    f"学習中の {v['intro_lexemes']} 語のうち {v['learning_unenriched']} 語は、英和辞書から自動で付けた意味のままです。"
                    if v["learning_unenriched"]
                    else "これから出題する語の意味が、英和辞書から自動で付けたままです。"
                )
                + "例文が無い語では「例文の中の意味」「例文の穴埋め」「派生語」の形式が出せません。",
                "result": "学習中の語 → これから出る語の順に、TOEIC で使う意味・品詞・例文・派生語・コロケーションが付きます。"
                "次に出題されたときから新しい形式が使えます。",
            }
        )
    if v["cloze"]:
        todo.append(
            {
                "cmd": "/generate-items cloze",
                "title": f"単語の例文問題を作る（対象 {len(v['cloze'])} 語）",
                "why": "作成済みの例文問題がある語は、「用法」の段階で TOEIC 形式の穴埋め問題（例文問題）が出せます。",
                "result": "学習中の語ごとに 1〜2 問、TOEIC Part 5 と同じ形式の穴埋め問題が作られ、文法問題と同じ検証を通ったものだけが追加されます。",
            }
        )
    return todo
