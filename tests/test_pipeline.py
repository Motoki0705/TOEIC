from __future__ import annotations

import json

from conftest import PROV

from toeic import pipeline
from toeic.content.loader import load_content


def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


def draft_item(stem, answer=2, kc="g.verb.voice"):
    return {
        "type": "part5_grammar", "stem": stem, "choices": ["review", "reviewing", "reviewed", "reviews"],
        "answer": answer, "kcs": [kc], "explanation_ja": "受動態", "translation_ja": "訳",
    }


def test_check_blind_reconcile(tmp_path, content_dir, content):
    batch = tmp_path / "gen" / "b1"
    draft = batch / "draft.jsonl"
    write_jsonl(draft, [
        draft_item("All expense reports must be ------- by the department manager before payment."),
        draft_item("The contract was ------- carefully by our legal team last week."),
        draft_item("The proposal will be ------- at the board meeting next Monday."),
        {"type": "part5_grammar", "stem": "No blank", "choices": ["a", "b", "c", "d"], "answer": 0, "kcs": ["g.x.y"], "explanation_ja": "x"},
    ])
    report = pipeline.check_items(content, draft)
    assert not report["ok"]
    assert [e["line"] for e in report["errors"]] == [4]

    blind = batch / "blind.jsonl"
    assert pipeline.blind_items(draft, blind) == 4
    for line in blind.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        assert set(row) == {"n", "stem", "choices"}

    write_jsonl(batch / "verdict.jsonl", [
        {"n": 1, "chosen": 2, "unique": True, "natural": True, "confidence": 5},
        {"n": 2, "chosen": 1, "unique": True, "natural": True, "confidence": 4},  # 不一致
        {"n": 3, "chosen": 2, "unique": False, "natural": True, "confidence": 4, "issues": "reviewing も可"},
    ])
    res = pipeline.reconcile_items(content, draft, batch / "verdict.jsonl", "b1", content_dir=content_dir)
    assert len(res["accepted"]) == 1
    assert len(res["rejected"]) == 3
    c2 = load_content(content_dir)
    assert not c2.errors
    new = [rec.item for rec in c2.items.values() if rec.item.provenance.batch == "b1"]
    assert len(new) == 1 and new[0].status == "approved" and new[0].provenance.verified_by

    # 同じ下書きをもう一度取り込んでも重複しない
    res2 = pipeline.reconcile_items(c2, draft, batch / "verdict.jsonl", "b1", content_dir=content_dir)
    assert not res2["accepted"]


def test_generation_plan(conn, content):
    from toeic import store

    plan = pipeline.generation_plan(conn, content, store.get_settings(conn))
    kcs = [g["kc"] for g in plan["grammar"]]
    assert set(kcs) == set(content.kcs)
    assert all(g["need"] > 0 for g in plan["grammar"])
    assert plan["enrich_pending"] > 0


def test_pending_enrich_by_deck(conn, content):
    from toeic import store

    settings = store.get_settings(conn)
    rows = pipeline.pending_enrich(conn, content, settings, limit=100, deck="tsl")
    assert rows and all("tsl" in r["decks"] for r in rows)
    assert [r["decks"]["tsl"] for r in rows] == sorted(r["decks"]["tsl"] for r in rows)
    assert pipeline.pending_enrich(conn, content, settings, deck="ai") == []


def test_enrich_check_and_apply(tmp_path, content_dir, content):
    path = tmp_path / "enrich.jsonl"
    write_jsonl(path, [
        {"id": "w.invoice", "pos": "noun", "senses": [
            {"ja": "請求書", "example": "Please find the invoice attached.", "example_ja": "請求書を添付します。"},
            {"ja": "送り状"},
        ], "collocations": ["issue an invoice"], "family": [{"lemma": "invoice", "pos": "verb"}]},
    ])
    report = pipeline.check_enrich(content, path)
    assert report["ok"], report
    dest = pipeline.apply_enrich(path, "e1", content_dir=content_dir)
    assert dest.exists()
    c2 = load_content(content_dir)
    lx = c2.lexemes["w.invoice"]
    assert lx.enriched and [s.id for s in lx.senses] == ["w.invoice.1", "w.invoice.2"]
    assert lx.senses[0].example
    from toeic.engine.vocab import _lexeme_info

    info = _lexeme_info(c2, "w.invoice.1")
    assert info["family"] == ["invoice（動）"] and info["ref_ja"] is None

    bad = tmp_path / "bad.jsonl"
    write_jsonl(bad, [{"id": "w.invoice", "senses": [{"id": "w.invoice.2", "ja": "x"}]}, {"id": "w.nonexistent", "pos": "noun"}])
    assert {e["line"] for e in pipeline.check_enrich(content, bad)["errors"]} == {1, 2}


def test_set_status_retires_item(conn, content_dir, content):
    iid = next(iter(content.items))
    conn.execute("INSERT INTO item_flags(item_id, at, note) VALUES(?, '2026', 'x')", (iid,))
    assert pipeline.flagged_report(conn, content)[0]["item_id"] == iid
    pipeline.set_item_status(conn, content, iid, "retired")
    c2 = load_content(content_dir)
    assert c2.items[iid].item.status == "retired"
    assert iid not in c2.approved_items()
    assert not pipeline.flagged_report(conn, c2)


_ = PROV
