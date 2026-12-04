"""文法 KC の習熟度推定（Elo 型）と、次に学ぶ KC の選択。

  P(正解) = σ(θ_kc − b_item)
  θ_kc   ← θ_kc   + K_user(n) · share · (y − P)
  b_item ← b_item − K_item(n) · (y − P)

y は正誤に解答時間を加味した値（正解でも遅ければ部分点）。
"""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass
from typing import Any

from toeic.config import study_day
from toeic.content.loader import Content
from toeic.engine.common import parse_iso

TARGET_MS = 20_000  # Part 5 の 1 問あたりの目安
MASTERY_P = 0.85  # 中くらいの難易度（b=0）の問題での予測正答率
MASTERY_MIN_N = 6
UNMASTER_P = 0.70
READY_P = 0.70  # 前提 KC がこの水準に達していれば次へ進める
TARGET_SUCCESS = 0.72  # 問題選択の狙い（難しすぎず易しすぎない）
MISCONCEPTION_WEIGHT = 0.3


def sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x))


def logit(p: float) -> float:
    return math.log(p / (1 - p))


def k_user(n: int, boost: float = 1.0) -> float:
    return boost * 1.2 / (1 + 0.08 * n)


def k_item(n: int) -> float:
    return 0.6 / (1 + 0.05 * n)


def outcome(correct: bool, response_ms: int | None, target_ms: int = TARGET_MS) -> float:
    if not correct:
        return 0.0
    if response_ms is None or response_ms <= target_ms:
        return 1.0
    over = (response_ms - target_ms) / (2 * target_ms)
    return max(0.6, 1.0 - 0.4 * over)


@dataclass
class KCState:
    kc_id: str
    theta: float = 0.0
    n: int = 0
    recent: list[int] | None = None
    last_at: str | None = None
    mastered_at: str | None = None

    @property
    def p(self) -> float:
        return sigmoid(self.theta)

    @property
    def recent_list(self) -> list[int]:
        return self.recent or []


def load_kc_states(conn: sqlite3.Connection) -> dict[str, KCState]:
    out = {}
    for r in conn.execute("SELECT * FROM kc_state"):
        out[r["kc_id"]] = KCState(
            kc_id=r["kc_id"],
            theta=r["theta"],
            n=r["n"],
            recent=json.loads(r["recent"]),
            last_at=r["last_at"],
            mastered_at=r["mastered_at"],
        )
    return out


def get_kc_state(conn: sqlite3.Connection, kc_id: str) -> KCState:
    r = conn.execute("SELECT * FROM kc_state WHERE kc_id=?", (kc_id,)).fetchone()
    if r is None:
        return KCState(kc_id=kc_id, recent=[])
    return KCState(kc_id, r["theta"], r["n"], json.loads(r["recent"]), r["last_at"], r["mastered_at"])


def log_theta(conn: sqlite3.Connection, s: KCState, at: str) -> None:
    conn.execute(
        "INSERT INTO kc_log(kc_id, at, study_day, theta) VALUES(?, ?, ?, ?)",
        (s.kc_id, at, study_day(parse_iso(at)), s.theta),
    )


def save_kc_state(conn: sqlite3.Connection, s: KCState) -> None:
    conn.execute(
        """INSERT INTO kc_state(kc_id, theta, n, recent, last_at, mastered_at) VALUES(?, ?, ?, ?, ?, ?)
           ON CONFLICT(kc_id) DO UPDATE SET theta=excluded.theta, n=excluded.n, recent=excluded.recent,
             last_at=excluded.last_at, mastered_at=excluded.mastered_at""",
        (s.kc_id, s.theta, s.n, json.dumps(s.recent_list[-10:]), s.last_at, s.mastered_at),
    )


def get_item_b(conn: sqlite3.Connection, item_id: str, prior: float = 0.0) -> tuple[float, int]:
    r = conn.execute("SELECT b, n FROM item_state WHERE item_id=?", (item_id,)).fetchone()
    return (r["b"], r["n"]) if r else (prior, 0)


def save_item_state(
    conn: sqlite3.Connection, item_id: str, b: float, correct: bool, response_ms: int | None, at: str
) -> None:
    conn.execute(
        """INSERT INTO item_state(item_id, b, n, n_correct, total_ms, last_at) VALUES(?, ?, 1, ?, ?, ?)
           ON CONFLICT(item_id) DO UPDATE SET b=excluded.b, n=n+1, n_correct=n_correct+excluded.n_correct,
             total_ms=total_ms+excluded.total_ms, last_at=excluded.last_at""",
        (item_id, b, int(correct), response_ms or 0, at),
    )


def is_mastered(s: KCState) -> bool:
    recent = s.recent_list[-MASTERY_MIN_N:]
    return s.p >= MASTERY_P and s.n >= MASTERY_MIN_N and sum(recent) >= len(recent) - 1


def update_elo(
    conn: sqlite3.Connection,
    kcs: list[str],
    item_id: str,
    b_prior: float,
    correct: bool,
    response_ms: int | None,
    at: str,
    chosen_misconception: str | None = None,
    boost: float = 1.0,
    y: float | None = None,
) -> dict[str, tuple[float, float]]:
    """1 回の解答で KC の θ と問題の b を更新する。{kc: (更新前 p, 更新後 p)} を返す。

    y（観測値 0〜1）を渡さなければ、正誤と解答時間から決める（リスニングは聞き直しの回数などから決めて渡す）。
    """
    y = outcome(correct, response_ms) if y is None else y
    b, n_item = get_item_b(conn, item_id, b_prior)
    changes: dict[str, tuple[float, float]] = {}
    share = 1.0 / max(1, len(kcs))
    preds = []
    for kc in kcs:
        s = get_kc_state(conn, kc)
        p = sigmoid(s.theta - b)
        preds.append(p)
        before = s.p
        s.theta += k_user(s.n, boost) * share * (y - p) * (1 if len(kcs) == 1 else 1.5)
        s.n += 1
        s.recent = s.recent_list + [1 if correct else 0]
        s.last_at = at
        changes[kc] = (before, s.p)
        save_kc_state(conn, s)
        log_theta(conn, s, at)
    if chosen_misconception and chosen_misconception not in kcs:
        # 誤答が示す誤解：その KC も「正解できなかった」観測として弱めに反映
        s = get_kc_state(conn, chosen_misconception)
        p = sigmoid(s.theta - b)
        s.theta -= MISCONCEPTION_WEIGHT * k_user(s.n) * p
        s.last_at = at
        save_kc_state(conn, s)
        log_theta(conn, s, at)
    p_avg = sum(preds) / len(preds) if preds else 0.5
    b_new = b - k_item(n_item) * (y - p_avg)
    save_item_state(conn, item_id, b_new, correct, response_ms, at)
    return changes


# --------------------------------------------------------------------------- 経路


@dataclass
class KCView:
    kc_id: str
    p: float
    n: int
    mastered: bool
    readiness: float
    priority: float
    items_total: int
    status: str  # mastered | learning | ready | locked | no_items


def kc_views(
    content: Content,
    states: dict[str, KCState],
    kcs: dict[str, Any] | None = None,
    items_by_kc: dict[str, list[str]] | None = None,
) -> dict[str, KCView]:
    """KC ごとの習熟・前提の充足・優先度。既定は文法の KC（リスニングは content.lkcs と lquestions_by_skill を渡す）。"""
    kcs = content.kcs if kcs is None else kcs
    items_by_kc = content.items_by_kc if items_by_kc is None else items_by_kc
    views: dict[str, KCView] = {}
    for kc_id, kc in kcs.items():
        s = states.get(kc_id, KCState(kc_id=kc_id, recent=[]))
        mastered = s.mastered_at is not None
        if kc.prerequisites:
            min_p = min(states.get(p, KCState(p)).p for p in kc.prerequisites)
            readiness = min(1.0, max(0.15, (min_p - 0.5) / (READY_P - 0.5)))
        else:
            readiness = 1.0
        n_items = len(items_by_kc.get(kc_id, []))
        priority = 0.0 if (mastered or n_items == 0) else kc.weight * (1 - s.p) * readiness
        if n_items == 0:
            status = "no_items"
        elif mastered:
            status = "mastered"
        elif s.n > 0:
            status = "learning"
        elif readiness >= 1.0:
            status = "ready"
        else:
            status = "locked"
        views[kc_id] = KCView(kc_id, s.p, s.n, mastered, readiness, priority, n_items, status)
    return views


def predicted_part5_grammar(content: Content, states: dict[str, KCState]) -> float:
    total_w = sum(kc.weight for kc in content.kcs.values()) or 1.0
    return sum(kc.weight * states.get(k, KCState(k)).p for k, kc in content.kcs.items()) / total_w
