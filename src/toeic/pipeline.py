"""サブエージェントによる教材生成の受け皿。

流れ（.claude/skills/generate-items が実行する）:
  1. toeic gen-plan               … 何をどれだけ作るか（弱点・在庫から計算）
  2. 生成サブエージェント            … var/gen/<batch>/draft.jsonl を書く
  3. toeic items check            … 形式・参照・重複のチェック
  4. toeic items blind            … 正解を伏せた版を作る
  5. 検証サブエージェント            … 伏せた版を自力で解き、判定を verdict.jsonl に書く
  6. toeic items reconcile        … 一致した問題だけを content/items/ に追加
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from toeic import config
from toeic.content.loader import Content
from toeic.engine import mastery
from toeic.engine.grammar import grammar_target
from toeic.engine.vocab import sense_queue
from toeic.models import BLANK, Item, Lexeme, LexemeOverlay, Provenance, normalize_stem

POOL_TARGET = 12  # 各 KC で「まだ解いていない問題」をこの数だけ保つ
NEAR_TARGET = 6  # そのうち、今の実力に合う難しさ（目安 ±NEAR_BAND）の問題をこの数だけ保つ
NEAR_BAND = 0.8
# スキル（.claude/skills/）の既定値。教材の生成ページの説明にも使う
PLAN_MAX_KCS = 6  # /generate-items 1 回で扱う KC の数
PER_KC_DEFAULT = 8  # 1 KC あたりの問題数
ENRICH_DEFAULT = 40  # /enrich-lexicon 1 回で補強する語数


# --------------------------------------------------------------------------- 計画


def generation_plan(conn: sqlite3.Connection, content: Content, settings: dict[str, Any], max_kcs: int = 6) -> dict[str, Any]:
    states = mastery.load_kc_states(conn)
    views = mastery.kc_views(content, states)
    attempted = {r[0] for r in conn.execute("SELECT DISTINCT item_id FROM attempts WHERE item_id IS NOT NULL")}
    flagged = {r[0] for r in conn.execute("SELECT DISTINCT item_id FROM item_flags WHERE resolved=0")}

    target = grammar_target(settings)
    grammar = []
    for kc_id, kc in content.kcs.items():
        items = content.items_by_kc.get(kc_id, [])
        unseen = [i for i in items if i not in attempted and i not in flagged]
        s = states.get(kc_id)
        theta = s.theta if s else 0.0
        suggested = round(max(-2.0, min(2.0, theta - mastery.logit(target) + 0.9)), 1)
        # 易しい問題が無いと、実力に合う問題を出せない（目安より難しすぎる問題しか残らない）
        near = [i for i in unseen if abs(content.items[i].item.difficulty_prior - suggested) <= NEAR_BAND]
        need = max(POOL_TARGET - len(unseen), NEAR_TARGET - len(near))
        if need <= 0:
            continue
        v = views[kc_id]
        # 問題がまだ無い KC は、前提の充足度と出題比率で優先度を見積もる
        priority = v.priority if v.priority > 0 else kc.weight * v.readiness * (0.3 if v.mastered else 1.0)
        grammar.append(
            {
                "kc": kc_id,
                "name": kc.name,
                "summary": kc.summary,
                "need": need,
                "unseen": len(unseen),
                "unseen_near": len(near),
                "total": len(items),
                "mastery": round(v.p, 2),
                "suggested_difficulty": suggested,
                "priority": round(priority, 4),
            }
        )
    grammar.sort(key=lambda g: -g["priority"])

    # 例文の穴埋めを作る語：学習中で、例文問題がまだ無い（記憶の持ちが長く、先に出せるようになる順）
    cloze = []
    for r in conn.execute(
        "SELECT ref FROM cards WHERE kind='vocab' ORDER BY stability DESC"
    ):
        sid = r["ref"]
        if sid in content.items_by_sense or sid not in content.senses:
            continue
        lx, sense = content.senses[sid]
        cloze.append({"sense": sid, "lemma": lx.lemma, "pos": lx.pos, "ja": sense.ja})
        if len(cloze) >= 30:
            break

    introduced = {r[0] for r in conn.execute("SELECT ref FROM cards WHERE kind='vocab'")}
    queue = sense_queue(content, settings)
    upcoming = [s for s in queue if s not in introduced][:100]
    enrich_targets = [
        content.senses[s][0].id
        for s in list(introduced) + upcoming
        if s in content.senses and not content.senses[s][0].enriched
    ]
    return {
        "grammar": grammar[:max_kcs],
        "grammar_total_kcs_needing": len(grammar),
        "vocab_cloze": cloze,
        "enrich_pending": len(dict.fromkeys(enrich_targets)),
        "flagged": sorted(flagged),
    }


# --------------------------------------------------------------------------- 問題


def _draft_rows(path: Path) -> list[tuple[int, dict | None, str | None]]:
    out = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            out.append((i, json.loads(line), None))
        except json.JSONDecodeError as e:
            out.append((i, None, f"JSON として読めません: {e}"))
    return out


def _to_item(row: dict, batch: str, generator: str) -> Item:
    row = {k: v for k, v in row.items() if k not in ("id", "status", "provenance")}
    row["provenance"] = Provenance(generator=generator, batch=batch, created_at=date.today())
    item = Item.model_validate(row)
    item.id = item.content_id()
    return item


def _tokens(stem: str) -> set[str]:
    return set(normalize_stem(stem.replace(BLANK, " ")).split())


def check_items(content: Content, path: Path) -> dict[str, Any]:
    errors: list[dict] = []
    warnings: list[dict] = []
    seen_ids: dict[str, int] = {}
    bank_tokens = [(rec.item.id, rec.item.kcs, _tokens(rec.item.stem)) for rec in content.items.values()]
    n = 0
    for line, row, err in _draft_rows(path):
        if err:
            errors.append({"line": line, "msg": err})
            continue
        n += 1
        try:
            item = _to_item(row, "check", "check")
        except ValidationError as e:
            msg = "; ".join(f"{'.'.join(map(str, x['loc'])) or '-'}: {x['msg']}" for x in e.errors())
            errors.append({"line": line, "msg": msg})
            continue
        for k in item.kcs + list(item.distractor_kcs.values()):
            if k not in content.kcs:
                errors.append({"line": line, "msg": f"未定義の KC {k}"})
        for s in item.senses:
            if s not in content.senses:
                errors.append({"line": line, "msg": f"未定義の語義 {s}"})
        if item.id in content.items:
            errors.append({"line": line, "msg": f"既存の問題と同じ問題文です（{item.id}）"})
        if item.id in seen_ids:
            errors.append({"line": line, "msg": f"{seen_ids[item.id]} 行目と同じ問題文です"})
        seen_ids[item.id] = line
        words = len(item.stem.split())
        if not 7 <= words <= 40:
            warnings.append({"line": line, "msg": f"問題文が {words} 語です（Part 5 は 10〜30 語程度）"})
        toks = _tokens(item.stem)
        for iid, kcs, other in bank_tokens:
            if set(kcs) & set(item.kcs) or not item.kcs:
                jac = len(toks & other) / max(1, len(toks | other))
                if jac >= 0.75:
                    warnings.append({"line": line, "msg": f"既存の問題 {iid} とよく似ています（類似度 {jac:.2f}）"})
                    break
        if item.type in ("vocab_cloze", "part5_vocab") and item.senses and item.senses[0] in content.senses:
            lx = content.senses[item.senses[0]][0]
            ans = item.choices[item.answer].lower()
            forms = {lx.lemma.lower(), *(f.lower() for f in lx.forms)}
            if ans not in forms and not ans.startswith(lx.lemma.lower()[: max(3, len(lx.lemma) - 3)]):
                warnings.append({"line": line, "msg": f"正解 {ans!r} が対象語 {lx.lemma!r} の形に見えません"})
    return {"ok": not errors, "count": n, "errors": errors, "warnings": warnings}


def blind_items(path: Path, out: Path) -> int:
    rows = [(line, row) for line, row, err in _draft_rows(path) if row is not None]
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as f:
        for line, row in rows:
            f.write(json.dumps({"n": line, "stem": row.get("stem"), "choices": row.get("choices")}, ensure_ascii=False) + "\n")
    return len(rows)


def _destination(content_dir: Path, item: Item) -> Path:
    if item.type == "part5_grammar":
        return content_dir / "items" / "grammar" / f"{item.kcs[0]}.jsonl"
    lemma = item.senses[0].split(".")[1] if item.senses else "misc"
    first = re.sub(r"[^a-z]", "", lemma[:1]) or "misc"
    return content_dir / "items" / "vocab" / f"{first}.jsonl"


def reconcile_items(
    content: Content,
    draft: Path,
    verdict: Path,
    batch: str,
    generator: str = "subagent:toeic-item-writer",
    verifier: str = "subagent:toeic-item-verifier",
    content_dir: Path | None = None,
) -> dict[str, Any]:
    content_dir = content_dir or config.CONTENT_DIR
    verdicts: dict[int, dict] = {}
    for _, v, _err in _draft_rows(verdict):
        if v is not None and "n" in v:
            verdicts[int(v["n"])] = v
    accepted, rejected = [], []
    taken = set(content.items)
    rejected_path = draft.parent / "rejected.jsonl"
    for line, row, err in _draft_rows(draft):
        if row is None:
            rejected.append({"line": line, "reason": err})
            continue
        try:
            item = _to_item(row, batch, generator)
        except ValidationError as e:
            rejected.append({"line": line, "reason": f"スキーマ不一致: {e.errors()[0]['msg']}"})
            continue
        v = verdicts.get(line)
        reason = None
        if item.id in taken:
            reason = "既存の問題と重複"
        elif v is None:
            reason = "検証結果がありません"
        elif v.get("chosen") != item.answer:
            reason = f"検証者は {v.get('chosen')} を選択（想定の正解は {item.answer}）"
        elif not v.get("unique", False):
            reason = f"正解が一つに定まらない: {v.get('issues', '')}"
        elif v.get("natural") is False:
            reason = f"英文が不自然: {v.get('issues', '')}"
        elif int(v.get("confidence", 0)) < 3:
            reason = f"検証者の確信度が低い（{v.get('confidence')}）"
        if reason:
            rejected.append({"line": line, "reason": reason, "item": row})
            continue
        item.status = "approved"
        item.provenance.verified_by = verifier
        dest = _destination(content_dir, item)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("a", encoding="utf-8") as f:
            f.write(json.dumps(item.model_dump(mode="json", exclude_none=True), ensure_ascii=False) + "\n")
        taken.add(item.id)
        accepted.append({"line": line, "id": item.id, "file": str(dest.relative_to(content_dir.parent))})
    if rejected:
        with rejected_path.open("w", encoding="utf-8") as f:
            for r in rejected:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return {"accepted": accepted, "rejected": rejected, "rejected_file": str(rejected_path) if rejected else None}


def set_item_status(conn: sqlite3.Connection, content: Content, item_id: str, status: str, note: str | None = None) -> Path:
    rec = content.items.get(item_id)
    if rec is None:
        raise KeyError(item_id)
    lines = rec.path.read_text(encoding="utf-8").splitlines()
    data = json.loads(lines[rec.line - 1])
    data["status"] = status
    lines[rec.line - 1] = json.dumps(data, ensure_ascii=False)
    rec.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    conn.execute("UPDATE item_flags SET resolved=1 WHERE item_id=?", (item_id,))
    conn.commit()
    return rec.path


def flagged_report(conn: sqlite3.Connection, content: Content) -> list[dict[str, Any]]:
    out = []
    for r in conn.execute(
        "SELECT item_id, GROUP_CONCAT(COALESCE(note,''), ' / ') AS notes, COUNT(*) AS n FROM item_flags WHERE resolved=0 GROUP BY item_id"
    ):
        rec = content.items.get(r["item_id"])
        out.append(
            {
                "item_id": r["item_id"],
                "flags": r["n"],
                "notes": r["notes"],
                "file": str(rec.path) if rec else None,
                "item": rec.item.model_dump(mode="json") if rec else None,
            }
        )
    return out


# --------------------------------------------------------------------------- 語彙の補強


def pending_enrich(
    conn: sqlite3.Connection, content: Content, settings: dict[str, Any], limit: int = 50, deck: str | None = None
) -> list[dict[str, Any]]:
    """補強が必要な語：学習中の語 → これから出す語の順。deck を指定すると、そのデッキの語だけ（デッキ内の順位順）。"""
    if deck:
        settings = {**settings, "vocab_decks": [deck]}
    introduced = [r[0] for r in conn.execute("SELECT DISTINCT ref FROM cards WHERE kind='vocab' ORDER BY created_at")]
    queue = sense_queue(content, settings)
    order = list(dict.fromkeys(introduced + [s for s in queue if s not in set(introduced)]))
    out, seen = [], set()
    for sid in order:
        if sid not in content.senses:
            continue
        lx = content.senses[sid][0]
        if lx.enriched or lx.id in seen or (deck and deck not in lx.decks):
            continue
        seen.add(lx.id)
        out.append(
            {
                "id": lx.id,
                "lemma": lx.lemma,
                "pos_guess": lx.pos,
                "senses": [s.model_dump(exclude_none=True) for s in lx.senses],
                "forms": lx.forms,
                "ref_ja": lx.ref_ja,
                "decks": lx.decks,
                "learning": sid in set(introduced),
            }
        )
        if len(out) >= limit:
            break
    return out


def _prepare_overlay(row: dict) -> dict:
    row = dict(row)
    lid = row.get("id", "")
    senses = row.get("senses")
    if senses:
        for i, s in enumerate(senses, start=1):
            s.setdefault("id", f"{lid}.{i}")
    return row


def check_enrich(content: Content, path: Path) -> dict[str, Any]:
    errors, n = [], 0
    for line, row, err in _draft_rows(path):
        if err:
            errors.append({"line": line, "msg": err})
            continue
        n += 1
        try:
            ov = LexemeOverlay.model_validate(_prepare_overlay(row))
        except ValidationError as e:
            errors.append({"line": line, "msg": "; ".join(x["msg"] for x in e.errors())})
            continue
        if ov.id not in content.lexemes:
            errors.append({"line": line, "msg": f"語 {ov.id} が見つかりません"})
            continue
        if ov.senses:
            ids = [s.id for s in ov.senses]
            if ids[0] != f"{ov.id}.1" or any(not i.startswith(ov.id + ".") for i in ids) or len(set(ids)) != len(ids):
                errors.append({"line": line, "msg": f"語義 id は {ov.id}.1, {ov.id}.2 ... の連番にしてください"})
            # 学習中の語義 id が消えないこと
            old_ids = {s.id for s in content.lexemes[ov.id].senses}
            if not old_ids <= set(ids):
                errors.append({"line": line, "msg": f"既存の語義 id {sorted(old_ids - set(ids))} を残してください"})
    return {"ok": not errors, "count": n, "errors": errors}


def is_private(lx: Lexeme) -> bool:
    """自分の本・自分で足した語にしかない語か（補強も git 管理外に置く）。"""
    return bool(lx.decks) and all(d == "custom" or d.startswith("book:") for d in lx.decks)


def apply_enrich(
    path: Path, batch: str, content: Content, content_dir: Path | None = None, user_dir: Path | None = None
) -> dict[Path, int]:
    """補強を保存する。公開の語彙は content/lexicon/enrich/、自分の本にしかない語は var/enrich/（git 管理外）。"""
    public = (content_dir or config.CONTENT_DIR) / "lexicon" / "enrich" / f"{batch}.jsonl"
    private = (user_dir or config.VAR_DIR) / "enrich" / f"{batch}.jsonl"
    out: dict[Path, list[str]] = {}
    for _, row, _err in _draft_rows(path):
        if row is not None:
            ov = LexemeOverlay.model_validate(_prepare_overlay(row))
            dest = private if is_private(content.lexemes[ov.id]) else public
            out.setdefault(dest, []).append(json.dumps(ov.model_dump(exclude_none=True), ensure_ascii=False) + "\n")
    for dest, lines in out.items():
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text("".join(lines), encoding="utf-8")
    return {dest: len(lines) for dest, lines in out.items()}


def new_batch_id(slug: str) -> str:
    from datetime import datetime

    slug = re.sub(r"[^a-z0-9]+", "-", slug.lower()).strip("-")[:30] or "batch"
    return datetime.now(config.TZ).strftime("%Y%m%d-%H%M%S") + "-" + slug


# --------------------------------------------------------------------------- リスニング

LISTEN_POOL_TARGET = 10  # 各技能で「まだ解いていない設問」をこの数だけ保つ
# 種類ごとの目安の語数（警告だけ。TOEIC の公式問題の長さから）
LISTEN_WORDS = {"lc_short": (5, 18), "lc_dictation": (6, 22), "part2": (3, 16), "part3": (70, 170), "part4": (70, 170)}
_DIGIT = re.compile(r"\d")


def listening_plan(conn: sqlite3.Connection, content: Content) -> list[dict[str, Any]]:
    """技能ごとの、まだ解いていない設問の数と不足数。"""
    attempted = {r[0] for r in conn.execute("SELECT DISTINCT item_id FROM attempts WHERE kind='listening'")}
    out = []
    for kc_id, kc in content.lkcs.items():
        qids = content.lquestions_by_skill.get(kc_id, [])
        unseen = sum(1 for q in qids if q not in attempted)
        out.append(
            {"skill": kc_id, "name": kc.name, "total": len(qids), "unseen": unseen,
             "need": max(0, LISTEN_POOL_TARGET - unseen)}
        )
    return out


def _to_set(row: dict, batch: str, generator: str):
    from toeic.models import ListeningSet

    row = {k: v for k, v in row.items() if k not in ("id", "status", "provenance")}
    row["provenance"] = Provenance(generator=generator, batch=batch, created_at=date.today())
    ls = ListeningSet.model_validate(row)
    ls.id = ls.content_id()
    return ls


def _set_text(ls) -> str:
    texts = [ln.text for ln in ls.lines]
    for q in ls.questions:
        texts += q.choices
    return " ".join(texts)


def check_listening(content: Content, path: Path) -> dict[str, Any]:
    errors: list[dict] = []
    warnings: list[dict] = []
    seen: dict[str, int] = {}
    bank = [(sid, _tokens(" ".join(ln.text for ln in rec.set.lines))) for sid, rec in content.lsets.items()]
    n = 0
    for line, row, err in _draft_rows(path):
        if err:
            errors.append({"line": line, "msg": err})
            continue
        n += 1
        try:
            ls = _to_set(row, "check", "check")
        except ValidationError as e:
            msg = "; ".join(f"{'.'.join(map(str, x['loc'])) or '-'}: {x['msg']}" for x in e.errors())
            errors.append({"line": line, "msg": msg})
            continue
        for q in ls.questions:
            if q.skill not in content.lkcs:
                errors.append({"line": line, "msg": f"未定義の技能 {q.skill}"})
        if ls.id in content.lsets:
            errors.append({"line": line, "msg": f"既存の問題と同じ英文です（{ls.id}）"})
        if ls.id in seen:
            errors.append({"line": line, "msg": f"{seen[ls.id]} 行目と同じ英文です"})
        seen[ls.id] = line
        # 数字・記号は読み方を決めておく（TTS の読み違いで正解が変わらないように）
        for i, ln in enumerate(ls.lines, start=1):
            if _DIGIT.search(ln.spoken):
                errors.append({"line": line, "msg": f"発話 {i} の読み上げに数字があります。say に語で書いてください（例: 8:45 → eight forty-five）"})
        if ls.type == "part2":
            q = ls.questions[0]
            for i, c in enumerate(q.choices_say or q.choices):
                if _DIGIT.search(c):
                    errors.append({"line": line, "msg": f"応答 {'ABC'[i]} の読み上げに数字があります。choices_say に語で書いてください"})
        lo, hi = LISTEN_WORDS[ls.type]
        words = len(" ".join(ln.text for ln in ls.lines).split())
        if not lo <= words <= hi:
            warnings.append({"line": line, "msg": f"発話が合計 {words} 語です（{ls.type} の目安は {lo}〜{hi} 語）"})
        toks = _tokens(" ".join(ln.text for ln in ls.lines))
        for sid, other in bank:
            jac = len(toks & other) / max(1, len(toks | other))
            if jac >= 0.7:
                warnings.append({"line": line, "msg": f"既存の問題 {sid} とよく似ています（類似度 {jac:.2f}）"})
                break
    return {"ok": not errors, "count": n, "errors": errors, "warnings": warnings}


def blind_listening(path: Path, out: Path) -> int:
    """検証役に渡す版：発話（だれが何を言ったか）と設問・選択肢だけ。正解・解説・技能・和訳は伏せる。"""
    rows = [(line, row) for line, row, err in _draft_rows(path) if row is not None]
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as f:
        for line, row in rows:
            speakers = {k: (v or {}).get("gender") for k, v in (row.get("speakers") or {}).items()}
            qs = []
            for q in row.get("questions") or []:
                if row.get("type") == "lc_dictation":
                    qs.append({"blank": q.get("blank")})
                elif row.get("type") == "part2":
                    qs.append({"responses": q.get("choices")})
                else:
                    qs.append({k: q.get(k) for k in ("question", "choices") if q.get(k) is not None})
            f.write(json.dumps({
                "n": line, "type": row.get("type"), "speakers": speakers,
                "transcript": [{"speaker": ln.get("speaker"), "text": ln.get("text")} for ln in row.get("lines") or []],
                **({"responder": row.get("responder")} if row.get("type") == "part2" else {}),
                "questions": qs,
            }, ensure_ascii=False) + "\n")
    return len(rows)


def _listening_reject_reason(ls, v: dict | None) -> str | None:
    if v is None:
        return "検証結果がありません"
    if v.get("natural") is False:
        return f"英文が不自然: {v.get('issues', '')}"
    answers = v.get("answers") or []
    if len(answers) != len(ls.questions):
        return f"検証結果の設問の数が違います（{len(answers)} / {len(ls.questions)}）"
    for i, (q, a) in enumerate(zip(ls.questions, answers, strict=True), start=1):
        if ls.type != "lc_dictation" and a.get("chosen") != q.answer:
            return f"設問 {i}: 検証者は {a.get('chosen')} を選択（想定の正解は {q.answer}）"
        if not a.get("unique", False):
            return f"設問 {i}: 正解が一つに定まらない: {a.get('issues', '')}"
        if int(a.get("confidence", 0) or 0) < 3:
            return f"設問 {i}: 検証者の確信度が低い（{a.get('confidence')}）"
    return None


def reconcile_listening(
    content: Content,
    draft: Path,
    verdict: Path,
    batch: str,
    generator: str = "subagent:toeic-listening-writer",
    verifier: str = "subagent:toeic-listening-verifier",
    content_dir: Path | None = None,
) -> dict[str, Any]:
    content_dir = content_dir or config.CONTENT_DIR
    verdicts = {int(v["n"]): v for _, v, _err in _draft_rows(verdict) if v is not None and "n" in v}
    accepted, rejected = [], []
    taken = set(content.lsets)
    for line, row, err in _draft_rows(draft):
        if row is None:
            rejected.append({"line": line, "reason": err})
            continue
        try:
            ls = _to_set(row, batch, generator)
        except ValidationError as e:
            rejected.append({"line": line, "reason": f"スキーマ不一致: {e.errors()[0]['msg']}"})
            continue
        reason = "既存の問題と重複" if ls.id in taken else _listening_reject_reason(ls, verdicts.get(line))
        if reason:
            rejected.append({"line": line, "reason": reason, "item": row})
            continue
        ls.status = "approved"
        ls.provenance.verified_by = verifier
        dest = content_dir / "listening" / "sets" / f"{ls.type}.jsonl"
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("a", encoding="utf-8") as f:
            f.write(json.dumps(ls.model_dump(mode="json", exclude_none=True, exclude_defaults=False), ensure_ascii=False) + "\n")
        taken.add(ls.id)
        accepted.append({"line": line, "id": ls.id, "file": str(dest.relative_to(content_dir.parent))})
    rejected_path = draft.parent / "rejected.jsonl"
    if rejected:
        with rejected_path.open("w", encoding="utf-8") as f:
            for r in rejected:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return {"accepted": accepted, "rejected": rejected, "rejected_file": str(rejected_path) if rejected else None}


def set_listening_status(content: Content, set_id: str, status: str) -> Path:
    rec = content.lsets.get(set_id)
    if rec is None:
        raise KeyError(set_id)
    lines = rec.path.read_text(encoding="utf-8").splitlines()
    data = json.loads(lines[rec.line - 1])
    data["status"] = status
    lines[rec.line - 1] = json.dumps(data, ensure_ascii=False)
    rec.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return rec.path


# --------------------------------------------------------------------------- 聞く教材（長文・言い回し）


def add_listen_material(content: Content, path: Path, batch: str, generator: str, content_dir: Path | None = None) -> dict[str, Any]:
    """長文（Passage）・言い回し（Phrase。scene のある行）の下書きを確かめ、content/listening/ に追加する。

    1 行でも誤りがあれば何も書かない。
    """
    from toeic.audio import UNSPEAKABLE
    from toeic.models import Passage, Phrase

    errors: list[dict] = []
    new: list[Passage | Phrase] = []
    seen = {**content.passages, **content.phrases}
    for line, row, err in _draft_rows(path):
        if err or row is None:
            errors.append({"line": line, "msg": err})
            continue
        model = Phrase if "scene" in row else Passage
        row = {k: v for k, v in row.items() if k not in ("status", "provenance")}
        try:
            x = model.model_validate({**row, "provenance": Provenance(generator=generator, batch=batch, created_at=date.today())})
        except ValidationError as e:
            errors.append({"line": line, "msg": "; ".join(f"{'.'.join(map(str, d['loc'])) or '-'}: {d['msg']}" for d in e.errors())})
            continue
        if isinstance(x, Phrase):
            x.id = x.content_id()
            spoken = [x.phrase_say or x.phrase, *(ex.spoken for ex in x.examples)]
        else:
            spoken = [ln.spoken for ln in x.lines]
        errors += [{"line": line, "msg": f"読み上げに数字・記号があります。say に語で書いてください: {t}"} for t in spoken if UNSPEAKABLE.search(t)]
        if x.id in seen:
            errors.append({"line": line, "msg": f"{x.id} はもうあります"})
        seen[x.id] = x
        new.append(x)
    report: dict[str, Any] = {"passages": 0, "phrases": 0, "errors": errors}
    if errors:
        return report
    root = (content_dir or config.CONTENT_DIR) / "listening"
    for x in new:
        if isinstance(x, Phrase):
            dest, kind = root / "phrases.jsonl", "phrases"
        else:
            name = re.sub(r"[^a-z0-9]+", "-", x.series.lower()).strip("-") if x.series else x.kind
            dest, kind = root / "passages" / f"{name}.jsonl", "passages"
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("a", encoding="utf-8") as f:
            f.write(json.dumps(x.model_dump(mode="json", exclude_none=True), ensure_ascii=False) + "\n")
        report[kind] += 1
    return report
