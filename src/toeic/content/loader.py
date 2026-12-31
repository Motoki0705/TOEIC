"""content/ 以下の教材と、var/ 以下の自分だけのデータを読み込み、索引を作る。

読み込み順（後のものが前のものを上書き）:
  1. content/lexicon/*.jsonl        … 公開データから取り込んだ語彙（NGSL → TSL の順）
  2. content/lexicon/enrich/*.jsonl … サブエージェントによる補強（品詞・TOEIC での意味・派生語）
  3. var/custom.yaml                … 自分で追加した語（git 管理外）
  4. var/books/<id>/words.tsv       … 自分の本の語リスト（git 管理外）
  5. var/enrich/*.jsonl             … 3・4 にしかない語の補強（git 管理外）

リスニング（content/listening/）: skills.yaml（技能の KC）、sets/*.jsonl（音声の台本と設問）、
passages/*.jsonl（長文）、
phrases.jsonl（言い回し）、voices.yaml（声の設定）、audio.jsonl と packs.json（音声ファイルの一覧と音声パック）。
"""

from __future__ import annotations

import csv
import json
import threading
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from pydantic import ValidationError

from toeic import config
from toeic.audio import (
    Clip,
    ClipInfo,
    PackInfo,
    VoiceConfig,
    clips_for,
    clips_for_passage,
    clips_for_phrase,
)
from toeic.models import (
    KC,
    Item,
    KCCategory,
    KCGraph,
    Lexeme,
    LexemeOverlay,
    ListeningSet,
    Passage,
    Phrase,
    Sense,
    lexeme_id,
)

# 同じ語が複数のデッキにあるときは、後に読んだデッキの意味を使う（TSL が最優先）
LEXICON_BASE_ORDER = ["ngsl", "nawl", "tsl"]


@dataclass
class ItemRecord:
    item: Item
    path: Path
    line: int


@dataclass
class ListeningRecord:
    set: ListeningSet
    path: Path
    line: int


@dataclass
class Book:
    id: str
    title: str
    levels: list[str] = field(default_factory=list)


@dataclass
class Content:
    lexemes: dict[str, Lexeme] = field(default_factory=dict)
    senses: dict[str, tuple[Lexeme, Sense]] = field(default_factory=dict)
    categories: list[KCCategory] = field(default_factory=list)
    kcs: dict[str, KC] = field(default_factory=dict)
    items: dict[str, ItemRecord] = field(default_factory=dict)
    items_by_kc: dict[str, list[str]] = field(default_factory=dict)
    items_by_sense: dict[str, list[str]] = field(default_factory=dict)
    books: dict[str, Book] = field(default_factory=dict)
    # リスニング
    lcategories: list[KCCategory] = field(default_factory=list)
    lkcs: dict[str, KC] = field(default_factory=dict)
    lsets: dict[str, ListeningRecord] = field(default_factory=dict)
    # 技能 → 設問 id（"l-xxxx#1"）。出題できる（approved の）問題だけ
    lquestions_by_skill: dict[str, list[str]] = field(default_factory=dict)
    voices: VoiceConfig | None = None
    lclips: dict[str, list[Clip]] = field(default_factory=dict)  # 問題 id → 再生する順のクリップ
    # 聞く教材（採点しない）
    passages: dict[str, Passage] = field(default_factory=dict)
    phrases: dict[str, Phrase] = field(default_factory=dict)
    extra_clips: dict[str, list[Clip]] = field(default_factory=dict)  # 長文・言い回しの id → 再生する順のクリップ
    audio_manifest: dict[str, ClipInfo] = field(default_factory=dict)
    audio_packs: dict[str, PackInfo] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def decks(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for lx in self.lexemes.values():
            for d in lx.decks:
                counts[d] = counts.get(d, 0) + 1
        return dict(sorted(counts.items()))

    def approved_items(self) -> list[Item]:
        return [r.item for r in self.items.values() if r.item.status == "approved"]


def _read_jsonl(path: Path, errors: list[str]) -> list[tuple[int, dict]]:
    rows = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        try:
            rows.append((i, json.loads(line)))
        except json.JSONDecodeError as e:
            errors.append(f"{path}:{i}: JSON として読めません: {e}")
    return rows


def _fmt_validation(path: Path, line: int | str, e: ValidationError) -> str:
    msgs = "; ".join(f"{'.'.join(map(str, err['loc'])) or '-'}: {err['msg']}" for err in e.errors())
    return f"{path}:{line}: {msgs}"


def _apply_overlays(enrich_dir: Path, content: Content) -> None:
    """補強（*.jsonl）を語彙に重ねる。後のファイルほど優先。"""
    errors = content.errors
    for path in sorted(enrich_dir.glob("*.jsonl")):
        for line, row in _read_jsonl(path, errors):
            try:
                ov = LexemeOverlay.model_validate(row)
            except ValidationError as e:
                errors.append(_fmt_validation(path, line, e))
                continue
            lx = content.lexemes.get(ov.id)
            if lx is None:
                errors.append(f"{path}:{line}: 補強対象の語 {ov.id} が見つかりません")
                continue
            # model_copy は検証しないので、Pydantic のオブジェクトのまま渡す
            update = {
                k: getattr(ov, k) for k in ("pos", "senses", "family", "collocations") if getattr(ov, k) is not None
            }
            content.lexemes[ov.id] = lx.model_copy(update={**update, "enriched": True})


def _load_lexicon(root: Path, user_dir: Path, content: Content) -> None:
    lex_dir = root / "lexicon"
    errors = content.errors
    base_files = sorted(
        lex_dir.glob("*.jsonl"),
        key=lambda p: (LEXICON_BASE_ORDER.index(p.stem) if p.stem in LEXICON_BASE_ORDER else 99, p.name),
    )
    for path in base_files:
        for line, row in _read_jsonl(path, errors):
            try:
                lx = Lexeme.model_validate(row)
            except ValidationError as e:
                errors.append(_fmt_validation(path, line, e))
                continue
            existing = content.lexemes.get(lx.id)
            if existing:
                # 後から読んだデッキ（TSL）の意味を優先しつつ、デッキ情報は統合する
                lx.decks = {**existing.decks, **lx.decks}
            content.lexemes[lx.id] = lx

    _apply_overlays(lex_dir / "enrich", content)

    custom = user_dir / "custom.yaml"
    if custom.exists():
        data = yaml.safe_load(custom.read_text(encoding="utf-8")) or []
        for i, row in enumerate(data):
            row.setdefault("decks", {"custom": i + 1})
            row.setdefault("id", lexeme_id(row.get("lemma", "")))
            for j, s in enumerate(row.get("senses", []), start=1):
                s.setdefault("id", f"{row['id']}.{j}")
            try:
                lx = Lexeme.model_validate(row)
            except ValidationError as e:
                errors.append(_fmt_validation(custom, f"#{i + 1}", e))
                continue
            if lx.id in content.lexemes:
                old = content.lexemes[lx.id]
                lx.decks = {**old.decks, **lx.decks}
            content.lexemes[lx.id] = lx


def _check_legacy_user_files(root: Path, content: Content) -> None:
    """以前は content/ に置いていた自分だけのデータが残っていたら、移す場所を案内する（content/ は git に入るため）。"""
    for book_dir in sorted(p for p in (root / "books").glob("*") if p.is_dir()):
        content.errors.append(
            f"{book_dir}: 本の語リストは var/books/ に置きます（git に入らない場所）。"
            f" `mv {book_dir} var/books/` で移してください"
        )
    if (root / "lexicon" / "custom.yaml").exists():
        content.errors.append(
            f"{root / 'lexicon' / 'custom.yaml'}: 自分で足す語は var/custom.yaml に置きます（git に入らない場所）。移してください"
        )


def _load_books(books_dir: Path, content: Content) -> None:
    errors = content.errors
    for book_dir in sorted(p for p in books_dir.glob("*") if p.is_dir()):
        meta_path = book_dir / "book.yaml"
        words_path = book_dir / "words.tsv"
        if not meta_path.exists() or not words_path.exists():
            continue
        meta = yaml.safe_load(meta_path.read_text(encoding="utf-8")) or {}
        book = Book(
            id=str(meta.get("id", book_dir.name)),
            title=str(meta.get("title", book_dir.name)),
            levels=[str(x) for x in meta.get("levels", [])],
        )
        content.books[book.id] = book
        deck = f"book:{book.id}"
        lines = [ln for ln in words_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        lines = [ln for ln in lines if not ln.lstrip().startswith("#")]
        reader = csv.DictReader(lines, delimiter="\t")
        for n, row in enumerate(reader, start=2):
            row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
            lemma = row.get("lemma", "")
            if not lemma:
                continue
            try:
                no = int(row.get("no") or n - 1)
            except ValueError:
                errors.append(f"{words_path}:{n}: no が整数ではありません")
                continue
            lid = lexeme_id(lemma)
            ja, pos = row.get("ja", ""), row.get("pos", "") or None
            phrase, phrase_ja = row.get("phrase") or None, row.get("phrase_ja") or None
            lx = content.lexemes.get(lid)
            if lx is None:
                if not ja:
                    errors.append(
                        f"{words_path}:{n}: {lemma!r} は意味（ja）が空で、既存の語彙にもありません。"
                        f" `toeic book fill {book.id}` で補完してください"
                    )
                    continue
                try:
                    lx = Lexeme(
                        id=lid,
                        lemma=lemma,
                        pos=pos or "other",
                        senses=[Sense(id=f"{lid}.1", ja=ja, example=phrase, example_ja=phrase_ja)],
                        decks={},
                    )
                except ValidationError as e:
                    errors.append(_fmt_validation(words_path, n, e))
                    continue
            else:
                senses = list(lx.senses)
                first = senses[0]
                senses[0] = first.model_copy(
                    update={
                        "ja": ja or first.ja,
                        "example": phrase or first.example,
                        "example_ja": phrase_ja or first.example_ja,
                    }
                )
                upd: dict = {"senses": senses}
                if pos:
                    upd["pos"] = pos
                try:
                    lx = Lexeme.model_validate({**lx.model_dump(), **upd, "senses": [s.model_dump() for s in senses]})
                except ValidationError as e:
                    errors.append(_fmt_validation(words_path, n, e))
                    continue
            lx.decks = {**lx.decks, deck: no}
            if row.get("level"):
                lx.level = row["level"]
            content.lexemes[lid] = lx


def _load_kcs(root: Path, content: Content) -> None:
    path = root / "grammar" / "kc_graph.yaml"
    if not path.exists():
        return
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    try:
        graph = KCGraph.model_validate(data)
    except ValidationError as e:
        content.errors.append(_fmt_validation(path, "-", e))
        return
    content.categories = graph.categories
    for kc in graph.kcs:
        if kc.id in content.kcs:
            content.errors.append(f"{path}: KC id が重複しています: {kc.id}")
        content.kcs[kc.id] = kc


def _load_items(root: Path, content: Content) -> None:
    items_dir = root / "items"
    for path in sorted(items_dir.rglob("*.jsonl")):
        if "_rejected" in path.parts:
            continue
        for line, row in _read_jsonl(path, content.errors):
            try:
                item = Item.model_validate(row)
            except ValidationError as e:
                content.errors.append(_fmt_validation(path, line, e))
                continue
            if item.id is None:
                item.id = item.content_id()
            if item.id in content.items:
                other = content.items[item.id]
                content.errors.append(
                    f"{path}:{line}: 問題 id {item.id} が {other.path}:{other.line} と重複しています"
                )
                continue
            content.items[item.id] = ItemRecord(item=item, path=path, line=line)


def _load_listening(root: Path, content: Content) -> None:
    ldir = root / "listening"
    if not ldir.is_dir():
        return
    errors = content.errors
    path = ldir / "skills.yaml"
    if path.exists():
        try:
            graph = KCGraph.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
        except ValidationError as e:
            errors.append(_fmt_validation(path, "-", e))
        else:
            content.lcategories = graph.categories
            for kc in graph.kcs:
                if kc.id in content.lkcs:
                    errors.append(f"{path}: KC id が重複しています: {kc.id}")
                content.lkcs[kc.id] = kc
    path = ldir / "voices.yaml"
    if path.exists():
        try:
            content.voices = VoiceConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
        except ValidationError as e:
            errors.append(_fmt_validation(path, "-", e))
    for path in sorted((ldir / "sets").glob("*.jsonl")):
        for line, row in _read_jsonl(path, errors):
            try:
                ls = ListeningSet.model_validate(row)
            except ValidationError as e:
                errors.append(_fmt_validation(path, line, e))
                continue
            if ls.id is None:
                ls.id = ls.content_id()
            if ls.id in content.lsets:
                other = content.lsets[ls.id]
                errors.append(f"{path}:{line}: 問題 id {ls.id} が {other.path}:{other.line} と重複しています")
                continue
            content.lsets[ls.id] = ListeningRecord(set=ls, path=path, line=line)
    for path in [*sorted((ldir / "passages").glob("*.jsonl")), ldir / "phrases.jsonl"]:
        model, dest = (Phrase, content.phrases) if path.name == "phrases.jsonl" else (Passage, content.passages)
        for line, row in _read_jsonl(path, errors) if path.exists() else []:
            try:
                x = model.model_validate(row)
            except ValidationError as e:
                errors.append(_fmt_validation(path, line, e))
                continue
            if x.id is None:
                x.id = x.content_id()
            if x.id in dest:
                errors.append(f"{path}:{line}: id {x.id} が重複しています")
                continue
            dest[x.id] = x
    path = ldir / "audio.jsonl"
    if path.exists():
        for line, row in _read_jsonl(path, errors):
            try:
                info = ClipInfo.model_validate(row)
            except ValidationError as e:
                errors.append(_fmt_validation(path, line, e))
                continue
            content.audio_manifest[info.key] = info
    path = ldir / "packs.json"
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            content.audio_packs = {k: PackInfo.model_validate(v) for k, v in data.items()}
        except (json.JSONDecodeError, ValidationError, AttributeError) as e:
            errors.append(f"{path}: 読めません: {e}")


def _index(content: Content) -> None:
    for lx in content.lexemes.values():
        for s in lx.senses:
            content.senses[s.id] = (lx, s)
    for iid, rec in content.items.items():
        if rec.item.status != "approved":
            continue
        for k in rec.item.kcs:
            content.items_by_kc.setdefault(k, []).append(iid)
        for s in rec.item.senses:
            content.items_by_sense.setdefault(s, []).append(iid)
    if content.voices is not None:
        for make, group in ((clips_for_passage, content.passages), (clips_for_phrase, content.phrases)):
            for ref, x in group.items():
                try:
                    content.extra_clips[ref] = make(x, content.voices)
                except KeyError as e:
                    content.errors.append(f"{ref}: 声を割り当てられません（voices.yaml に {e} がありません）")
    for sid, rec in content.lsets.items():
        if content.voices is not None:
            try:
                content.lclips[sid] = clips_for(rec.set, content.voices)
            except KeyError as e:  # voices.yaml に無い訛り・性別・種類
                content.errors.append(f"{rec.path}:{rec.line}: 声を割り当てられません（voices.yaml に {e} がありません）")
        if rec.set.status != "approved":
            continue
        for i, q in enumerate(rec.set.questions):
            content.lquestions_by_skill.setdefault(q.skill, []).append(f"{sid}#{i + 1}")


def load_content(root: Path | None = None, user_dir: Path | None = None) -> Content:
    """root: 教材（既定 content/）。user_dir: 自分だけのデータ（既定 var/）。"""
    root = root or config.CONTENT_DIR
    user_dir = user_dir or config.VAR_DIR
    content = Content()
    _check_legacy_user_files(root, content)
    _load_lexicon(root, user_dir, content)
    _load_books(user_dir / "books", content)
    _apply_overlays(user_dir / "enrich", content)  # 本・自分で足した語だけの補強（git 管理外）
    _load_kcs(root, content)
    _load_items(root, content)
    _load_listening(root, content)
    _index(content)
    return content


# --------------------------------------------------------------------------- キャッシュ


def _signature(root: Path, user_dir: Path) -> tuple:
    files = [*root.rglob("*"), *(user_dir / "books").rglob("*"), *(user_dir / "enrich").glob("*"), user_dir / "custom.yaml"]
    sig = []
    for p in sorted(files):
        if p.is_file() and p.suffix in {".jsonl", ".yaml", ".yml", ".tsv", ".json"}:
            st = p.stat()
            sig.append((str(p), st.st_mtime_ns, st.st_size))
    return tuple(sig)


class ContentCache:
    """教材ファイルが更新されたら自動で読み直す（サーバ起動中にサブエージェントが問題を追加しても反映される）。"""

    def __init__(self, root: Path | None = None, user_dir: Path | None = None) -> None:
        self.root = root or config.CONTENT_DIR
        self.user_dir = user_dir or config.VAR_DIR
        self._lock = threading.Lock()
        self._sig: tuple | None = None
        self._content: Content | None = None

    def get(self) -> Content:
        sig = _signature(self.root, self.user_dir)
        with self._lock:
            if self._content is None or sig != self._sig:
                self._content = load_content(self.root, self.user_dir)
                self._sig = sig
            return self._content
