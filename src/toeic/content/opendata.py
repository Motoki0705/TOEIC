"""公開データ（TSL / NGSL / NAWL / EJDict）と自作の語リストから content/lexicon/*.jsonl を作る。

- TSL 1.2, NGSL 1.2, NAWL 1.2 : Browne, Culligan & Phillips, CC BY-SA 4.0  https://www.newgeneralservicelist.com/
- EJDict-hand                 : kujirahand, CC0                            https://github.com/kujirahand/EJDict
- content/lexicon/sources/<deck>.tsv : 自作の語リスト（AI 研究・エンジニアリングの語など）。意味もここに書く

ここで作る日本語訳は英和辞書の先頭の語義を機械的に短くしたもの。
TOEIC での意味・品詞の精度は `/enrich-lexicon`（サブエージェント）で上げる。
"""

from __future__ import annotations

import csv
import io
import json
import re
import string
import urllib.request
from pathlib import Path

from toeic import config
from toeic.models import Lexeme, Sense, lexeme_id

NGSL_BASE = "https://www.newgeneralservicelist.com/s/"
TSL_FILES = ["TSL_12_stats.csv", "TSL_12_lemmatized_for_teaching.csv", "TSL_12_definitions.xlsx"]
NGSL_FILES = ["NGSL_12_stats.csv", "NGSL_12_lemmatized_for_teaching.csv"]
NAWL_FILES = ["NAWL_12_stats.csv", "NAWL_12_lemmatized_for_teaching.csv", "NAWL_12_with_en_definitions.csv"]
EJDICT_COMMIT = "b27d95fb425833258bc4017896cfc941c68c0183"
EJDICT_BASE = f"https://raw.githubusercontent.com/kujirahand/EJDict/{EJDICT_COMMIT}/src/"

MAX_DOWNLOAD = 5 * 1024 * 1024


def _download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "toeic-trainer/0.1"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read(MAX_DOWNLOAD + 1)
    if len(data) > MAX_DOWNLOAD:
        raise RuntimeError(f"想定より大きいファイルです: {url}")
    dest.write_bytes(data)


def fetch_all(raw_dir: Path | None = None, force: bool = False) -> Path:
    raw_dir = raw_dir or config.RAW_DIR
    for name in TSL_FILES + NGSL_FILES + NAWL_FILES:
        dest = raw_dir / "ngsl" / name
        if force or not dest.exists():
            _download(NGSL_BASE + name, dest)
    for letter in string.ascii_lowercase:
        dest = raw_dir / "ejdict" / f"{letter}.txt"
        if force or not dest.exists():
            _download(f"{EJDICT_BASE}{letter}.txt", dest)
    return raw_dir


# --------------------------------------------------------------------------- EJDict


def load_ejdict(raw_dir: Path | None = None) -> dict[str, str]:
    raw_dir = raw_dir or config.RAW_DIR
    index: dict[str, str] = {}
    exact: set[str] = set()
    for path in sorted((raw_dir / "ejdict").glob("*.txt")):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "\t" not in line:
                continue
            head, gloss = line.split("\t", 1)
            for word in head.split(","):
                word = word.strip()
                key = word.lower()
                if not key:
                    continue
                is_exact = word == key  # 小文字の見出し（固有名詞でない）を優先
                if key not in index or (is_exact and key not in exact):
                    index[key] = gloss.strip()
                    if is_exact:
                        exact.add(key)
    return index


_LABELS = re.compile(r"\[[^\]]*\]|《[^》]*》|〈[CU]〉")
_BRACKETS = re.compile(r"〈[^〉]*〉|\([^)]*\)|（[^）]*）|\{[^}]*\}|【[^】]*】")
_ELLIPSIS = re.compile(r"…[をにのがへとではも]?")


# 〈人〉を・(…の)に のように、取り除いた補足の直後に残った助詞だけを落とす（「のこぎり」の「の」は残す）
_LEADING_PARTICLE = re.compile(r"^(?:\x00[をにがへとでのは]?)+(?=\S)")


_QUOTED_PARTICLE = re.compile(r"[‘'][をにがへとでのはも]+[’']")


def _clean_term(t: str) -> str:
    t = _QUOTED_PARTICLE.sub("\x00", t)
    t = _BRACKETS.sub("\x00", t)
    t = _ELLIPSIS.sub("\x00", t)
    t = t.replace("‘", "").replace("’", "").replace("'", "").replace("『", "").replace("』", "")
    t = t.strip(" 　,，;；・=")
    t = _LEADING_PARTICLE.sub("", t).replace("\x00", "").strip(" 　,，;；・=")
    return re.sub(r"^を(?=\S)", "", t)  # 「を」で始まる日本語の語は無いので常に落とす


def _is_japanese(t: str) -> bool:
    return bool(t) and not re.fullmatch(r"[A-Za-z0-9\s.,\-]+", t)


def _terms(segment: str) -> list[str]:
    # 括弧の中に読点があることがあるので、括弧を先に取り除いてから分割する（位置は \x00 で残す）
    segment = _BRACKETS.sub("\x00", segment)
    out = []
    for t in re.split(r"[,，;；]", segment):
        t = _clean_term(t)
        if _is_japanese(t):
            out.append(t)
    return out


def short_gloss(raw: str, max_terms: int = 3, max_len: int = 22) -> str:
    """EJDict の語義から、選択肢に使える短い日本語訳を作る。

    『』で囲まれた主要な訳を優先し、足りなければ最初の語義の訳で埋める。
    """
    if not raw:
        return ""
    segments = [s for s in raw.split(" / ") if s.strip()]
    stripped = [_LABELS.sub("", s) for s in segments]
    marked: list[str] = []
    for seg in stripped[:2]:
        for m in re.findall(r"『([^』]+)』", _BRACKETS.sub("\x00", seg)):
            for t in re.split(r"[,，;；]", m):
                t = _clean_term(t)
                if _is_japanese(t):
                    marked.append(t)
    terms = marked + (_terms(stripped[0]) if stripped else [])
    if not terms:
        for seg in stripped[1:]:
            terms = _terms(seg)
            if terms:
                break
    seen: list[str] = []
    for t in terms:
        if t not in seen:
            seen.append(t)
    picked: list[str] = []
    for t in seen:
        if len(picked) >= max_terms:
            break
        if picked and len("，".join(picked + [t])) > max_len:
            break
        picked.append(t)
    return "，".join(picked)


_VERB_ENDINGS = tuple("うくぐすつぬぶむる")
_ADJ_ENDINGS = ("な", "の", "い", "的", "た", "ある")


# 機能語（閉じた品詞）は推定せずに決める。NGSL の上位に多く、誤ると誤答の選択肢が不自然になる
_FUNCTION_WORDS: dict[str, str] = {
    **dict.fromkeys(
        "about above across after against along among around as at before behind below beneath beside besides"
        " between beyond by despite down during except for from in inside into like near of off on onto"
        " opposite out outside over past per regarding since than through throughout till to toward towards"
        " under underneath unlike until up upon via with within without".split(),
        "prep",
    ),
    **dict.fromkeys(
        "and but or nor so yet because although though unless whereas whether while if once".split(), "conj"
    ),
    **dict.fromkeys(
        "i me my mine myself you your yours yourself yourselves he him his himself she her hers herself it its"
        " itself we us our ours ourselves they them their theirs themselves who whom whose which what whoever"
        " whatever anyone anybody anything everyone everybody everything someone somebody something nobody"
        " nothing none".split(),
        "pron",
    ),
    **dict.fromkeys(
        "a an the this that these those each every either neither another some any no all both few many much"
        " several such".split(),
        "det",
    ),
    **dict.fromkeys(
        "not never very also too just only even still already ever often always sometimes usually here there"
        " now then however therefore".split(),
        "adv",
    ),
}


def guess_pos(lemma: str, forms: list[str], raw_gloss: str) -> str:
    """品詞の推定（暫定）。TSL の活用形と英和辞書の訳語の語尾から推定する。

    精度は高くないので、TOEIC で使う語は /enrich-lexicon で品詞を確定させる。
    """
    if lemma.lower() in _FUNCTION_WORDS:
        return _FUNCTION_WORDS[lemma.lower()]
    infl = {f.lower() for f in forms} - {lemma.lower()}
    first = raw_gloss.split(" / ")[0] if raw_gloss else ""
    noun_marker = "〈C〉" in first or "〈U〉" in first
    verb_marker = "‘を'" in first or "…を" in first[:8] or "〈人〉に" in first or "〈人〉を" in first
    term = (_terms(_LABELS.sub("", first)) or [""])[0]
    verb_like = term.endswith(_VERB_ENDINGS) or term.endswith("する")
    if " " in lemma:
        return "phrase"
    if any(f.endswith(("ed", "ing")) for f in infl):  # 動詞の活用形を持つ
        if verb_marker or (verb_like and not noun_marker):
            return "verb"
        if term.endswith(_ADJ_ENDINGS):
            return "adj"
        return "noun"
    if infl:  # 複数形だけを持つ
        return "noun"
    if term.endswith(("に", "く", "て", "して", "か")) or (lemma.endswith("ly") and not term.endswith(_ADJ_ENDINGS)):
        return "adv"
    if noun_marker:
        return "noun"
    if verb_marker or term.endswith(("する", "させる")):
        return "verb"
    if term.endswith(_ADJ_ENDINGS) or lemma.endswith(("ful", "ous", "ive", "able", "ible", "al", "ic", "ent", "ant")):
        return "adj"
    return "noun"


# --------------------------------------------------------------------------- 語彙リスト


def _read_csv(path: Path) -> list[list[str]]:
    text = path.read_bytes().decode("utf-8", errors="strict") if _is_utf8(path) else path.read_bytes().decode("latin-1")
    rows = []
    for row in csv.reader(io.StringIO(text)):
        if not row or row[0].startswith("#"):
            continue
        rows.append([c.strip() for c in row])
    return rows


def _is_utf8(path: Path) -> bool:
    try:
        path.read_bytes().decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def _read_ranked(stats_csv: Path) -> list[tuple[str, int]]:
    rows = _read_csv(stats_csv)
    out = []
    for row in rows[1:]:
        if len(row) < 2 or not row[0]:
            continue
        try:
            out.append((row[0].strip(), int(float(row[1]))))
        except ValueError:
            continue
    return out


def _read_forms(lemmatized_csv: Path) -> dict[str, list[str]]:
    forms: dict[str, list[str]] = {}
    for row in _read_csv(lemmatized_csv):
        words = [w for w in row if w]
        if words:
            forms[words[0].lower()] = words
    return forms


def _read_definitions(xlsx: Path) -> dict[str, str]:
    try:
        import openpyxl
    except ImportError:  # 定義は任意
        return {}
    wb = openpyxl.load_workbook(xlsx, read_only=True)
    out: dict[str, str] = {}
    for row in wb.worksheets[0].iter_rows(min_row=2, values_only=True):
        if row and row[0] and row[1]:
            out[str(row[0]).strip().lower()] = str(row[1]).strip()
    return out


def _read_nawl_definitions(path: Path) -> dict[str, dict[str, str]]:
    """NAWL の定義ファイル（英語の定義・品詞・日本語訳）。"""
    out: dict[str, dict[str, str]] = {}
    for row in _read_csv(path)[1:]:
        if len(row) >= 4 and row[0]:
            out[row[0].lstrip("\ufeff").lower()] = {"en": row[1], "pos": row[2], "ja": row[3]}
    return out


# NAWL の品詞の書き方 → このアプリの品詞（接頭辞などは語として出さない）
_NAWL_POS = {"n": "noun", "n pl.": "noun", "adj": "adj", "verb": "verb", "adv": "adv", "prep": "prep", "det": "det", "pron": "pron"}


def short_terms(text: str, max_terms: int = 3, max_len: int = 22) -> str:
    """「；」「，」区切りの訳語を、選択肢に使える長さに短くする。"""
    out: list[str] = []
    for t in re.split(r"[,，;；、]", text):
        t = t.strip(" 　")
        if not t or t in out:
            continue
        if out and len("，".join([*out, t])) > max_len:
            break
        out.append(t)
        if len(out) >= max_terms:
            break
    return "，".join(out)


def build_deck(
    deck: str,
    ranked: list[tuple[str, int]],
    forms: dict[str, list[str]],
    ejdict: dict[str, str],
    definitions: dict[str, str] | None = None,
    glosses: dict[str, str] | None = None,
    pos_hints: dict[str, str] | None = None,
) -> tuple[list[Lexeme], list[str]]:
    """glosses・pos_hints（語 → 日本語訳・品詞）があれば、英和辞書より優先する。"""
    lexemes, missing = [], []
    definitions = definitions or {}
    glosses = glosses or {}
    pos_hints = pos_hints or {}
    for word, rank in ranked:
        key = word.lower()
        wforms = forms.get(key, [word])
        raw = ejdict.get(key, "")
        if not raw:
            # 活用形で引く（綴りが大きく違う形＝別の語は使わない）
            stem = key[: max(3, len(key) - 3)]
            for f in wforms:
                if f.lower().startswith(stem):
                    raw = ejdict.get(f.lower(), "")
                    if raw:
                        break
        ja = short_terms(glosses[key]) if glosses.get(key) else short_gloss(raw)
        if not ja:
            missing.append(word)
            continue
        lid = lexeme_id(word)
        lexemes.append(
            Lexeme(
                id=lid,
                lemma=word,
                pos=pos_hints.get(key) or guess_pos(word, wforms, raw),  # type: ignore[arg-type]
                senses=[Sense(id=f"{lid}.1", ja=ja, en=definitions.get(key))],
                forms=[f for f in wforms if f.lower() != key],
                decks={deck: rank},
                ref_ja=raw[:200],
            )
        )
    return lexemes, missing


def write_jsonl(lexemes: list[Lexeme], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for lx in lexemes:
            f.write(json.dumps(lx.model_dump(exclude_defaults=True), ensure_ascii=False) + "\n")


def import_open_data(raw_dir: Path | None = None, content_dir: Path | None = None) -> dict[str, dict]:
    raw_dir = raw_dir or config.RAW_DIR
    content_dir = content_dir or config.CONTENT_DIR
    ejdict = load_ejdict(raw_dir)
    ngsl_dir = raw_dir / "ngsl"
    report = {}
    specs = [
        ("tsl", "TSL_12_stats.csv", "TSL_12_lemmatized_for_teaching.csv", "TSL_12_definitions.xlsx"),
        ("ngsl", "NGSL_12_stats.csv", "NGSL_12_lemmatized_for_teaching.csv", None),
    ]
    for deck, stats, lemm, defs in specs:
        ranked = _read_ranked(ngsl_dir / stats)
        forms = _read_forms(ngsl_dir / lemm)
        definitions = _read_definitions(ngsl_dir / defs) if defs else {}
        lexemes, missing = build_deck(deck, ranked, forms, ejdict, definitions)
        write_jsonl(lexemes, content_dir / "lexicon" / f"{deck}.jsonl")
        report[deck] = {"words": len(lexemes), "missing_gloss": missing}

    # NAWL（学術語）: 日本語訳と品詞は NAWL の定義ファイルのものを使う。TSL と重なる語は TSL の意味が優先される（loader）
    nawl_defs = _read_nawl_definitions(ngsl_dir / "NAWL_12_with_en_definitions.csv")
    usable = {w: d for w, d in nawl_defs.items() if d["pos"] in _NAWL_POS}
    ranked = [(w, r) for w, r in _read_ranked(ngsl_dir / "NAWL_12_stats.csv") if w.lower() in usable]
    lexemes, missing = build_deck(
        "nawl", ranked, _read_forms(ngsl_dir / "NAWL_12_lemmatized_for_teaching.csv"), ejdict,
        definitions={w: d["en"] for w, d in usable.items() if d["en"]},
        glosses={w: d["ja"] for w, d in usable.items()},
        pos_hints={w: _NAWL_POS[d["pos"]] for w, d in usable.items()},
    )
    write_jsonl(lexemes, content_dir / "lexicon" / "nawl.jsonl")
    report["nawl"] = {"words": len(lexemes), "missing_gloss": missing}

    # 自作の語リスト（content/lexicon/sources/<deck>.tsv）。ほかのデッキにある語は入れない（意味が食い違わないように）
    taken = {lx.lemma.lower() for path in (content_dir / "lexicon").glob("*.jsonl") if path.stem in report for lx in _read_lexemes(path)}
    for tsv in sorted((content_dir / "lexicon" / "sources").glob("*.tsv")):
        lexemes, skipped = build_curated(tsv.stem, tsv, ejdict, taken)
        write_jsonl(lexemes, content_dir / "lexicon" / f"{tsv.stem}.jsonl")
        report[tsv.stem] = {"words": len(lexemes), "missing_gloss": [], "skipped": skipped}
    return report


def _read_lexemes(path: Path) -> list[Lexeme]:
    return [Lexeme.model_validate_json(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def build_curated(deck: str, tsv: Path, ejdict: dict[str, str], taken: set[str]) -> tuple[list[Lexeme], list[str]]:
    """自作の語リスト（タブ区切り: 見出し語・品詞・意味・活用形）から語彙を作る。行の順が出題順。

    活用形は空白区切り。空なら規則変化で作り、"-" なら活用形なし。
    """
    lexemes: list[Lexeme] = []
    skipped: list[str] = []
    seen: set[str] = set()
    for line in tsv.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        cols = [c.strip() for c in line.split("\t")]
        if len(cols) < 3 or cols[0] == "lemma":
            continue
        lemma, pos, ja = cols[:3]
        key = lemma.lower()
        if key in taken or key in seen:
            skipped.append(lemma)
            continue
        seen.add(key)
        given = cols[3] if len(cols) > 3 else ""
        forms = [] if given == "-" else given.split() if given else regular_forms(lemma, pos)
        lid = lexeme_id(lemma)
        lexemes.append(
            Lexeme(
                id=lid,
                lemma=lemma,
                pos=pos,  # type: ignore[arg-type]
                senses=[Sense(id=f"{lid}.1", ja=ja)],
                forms=[f for f in forms if f.lower() != key],
                decks={deck: len(lexemes) + 1},
                ref_ja=ejdict.get(key, "")[:200] or None,
            )
        )
    return lexemes, skipped


def regular_forms(lemma: str, pos: str) -> list[str]:
    """規則変化の活用形（不規則なものは TSV に書く）。"""
    w = lemma
    if pos == "noun":
        if w.endswith(("s", "x", "z", "ch", "sh")):
            return [w + "es"]
        if w.endswith("y") and w[-2:-1] not in "aeiou":
            return [w[:-1] + "ies"]
        return [w + "s"]
    if pos == "verb":
        if w.endswith("y") and w[-2:-1] not in "aeiou":
            third, past = w[:-1] + "ies", w[:-1] + "ied"
        else:
            third = w + "es" if w.endswith(("s", "x", "z", "ch", "sh", "o")) else w + "s"
            past = w + "d" if w.endswith("e") else w + "ed"
        ing = w[:-1] + "ing" if w.endswith("e") and not w.endswith("ee") else w + "ing"
        return [third, past, ing]
    return []
