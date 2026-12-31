"""リスニングの音声：発話ごとの音声ファイル（クリップ）の割り当てと、置き場所・音声パック。

- クリップの key は「モデル・声・話し方の指示・読み上げる英文」から計算する。教材や声の設定を変えると
  key が変わり、作り直しが必要だとわかる。
- 音声は var/audio/<key>.mp3（git 管理外）に置く。リポジトリには content/listening/audio.jsonl
  （key ごとのハッシュ・長さ・どの音声パックに入っているか）と packs.json（音声パックの URL）だけを入れ、
  音声パックは GitHub Releases で配る。アプリの画面から `fetch_packs` でダウンロードする。
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import shutil
import tempfile
import threading
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from toeic import config
from toeic.models import ListeningSet, Passage, Phrase

AUDIO_EXT = ".mp3"
KEY_RE = re.compile(r"[0-9a-f]{16}")
UNSPEAKABLE = re.compile(r"[\d$%&~@#*_<>\[\]{}|/\\]")  # 読み方が決まらない文字（読み上げ用の英文には使わない）


def audio_dir() -> Path:
    return config.VAR_DIR / "audio"


# --------------------------------------------------------------------------- 声の設定


class VoiceConfig(BaseModel):
    """content/listening/voices.yaml"""

    model_config = ConfigDict(extra="forbid")
    model: str
    style: str
    accents: dict[str, str]
    pace: dict[str, str]
    styles: dict[str, str] = Field(default_factory=dict)  # 種類ごとの指示（無ければ style）
    voices: dict[str, dict[str, list[str]]] = Field(default_factory=dict)

    def style_for(self, accent: str, set_type: str) -> str:
        text = " ".join(self.styles.get(set_type, self.style).split())
        return text.format(accent=self.accents[accent], pace=self.pace[set_type])

    def problems(self) -> list[str]:
        out = []
        for accent in ("us", "uk", "ca", "au"):
            if accent not in self.accents:
                out.append(f"accents に {accent} がありません")
            for gender in ("female", "male"):
                if not self.voices.get(accent, {}).get(gender):
                    out.append(f"voices.{accent}.{gender} に声がありません")
        for t in ("lc_short", "lc_dictation", "part2", "part3", "part4", "story", "talk", "phrase"):
            if t not in self.pace:
                out.append(f"pace に {t} がありません")
        for name, style in {"style": self.style, **{f"styles.{k}": v for k, v in self.styles.items()}}.items():
            try:
                style.format(accent="", pace="")
            except (KeyError, IndexError) as e:
                out.append(f"{name} に使えない置き換え {e} があります（使えるのは {{accent}} と {{pace}}）")
        return out


@dataclass(frozen=True)
class Clip:
    key: str
    kind: str  # line | choice
    index: int  # 発話の番号 / 応答の番号
    speaker: str
    text: str  # 表示用
    spoken: str  # 読み上げる英文
    voice: str
    style: str
    model: str


def voice_map(ls: ListeningSet, cfg: VoiceConfig) -> dict[str, str]:
    """話し手 → 声。同じ訛り・性別の話し手が複数いれば別の声にする（問題ごとに決まった声）。"""
    seed = int(hashlib.sha1((ls.id or ls.content_id()).encode()).hexdigest()[:8], 16)
    used: dict[tuple[str, str], int] = {}
    out = {}
    for name in sorted(ls.speakers):
        sp = ls.speakers[name]
        pool = cfg.voices[sp.accent][sp.gender]
        k = used.get((sp.accent, sp.gender), 0)
        used[(sp.accent, sp.gender)] = k + 1
        out[name] = pool[(seed + k) % len(pool)]
    return out


def clip_key(model: str, voice: str, style: str, spoken: str) -> str:
    raw = json.dumps([model, voice, style, " ".join(spoken.split())], ensure_ascii=False)
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def clips_for(ls: ListeningSet, cfg: VoiceConfig) -> list[Clip]:
    """再生する順のクリップ。Part 2 は質問のあとに応答 (A)(B)(C) が続く。"""
    voices = voice_map(ls, cfg)

    def make(kind: str, index: int, speaker: str, text: str, spoken: str) -> Clip:
        style = cfg.style_for(ls.speakers[speaker].accent, ls.type)
        voice = voices[speaker]
        return Clip(clip_key(cfg.model, voice, style, spoken), kind, index, speaker, text, spoken, voice, style, cfg.model)

    out = [make("line", i, ln.speaker, ln.text, ln.spoken) for i, ln in enumerate(ls.lines)]
    if ls.type == "part2" and ls.responder:
        q = ls.questions[0]
        for i, c in enumerate(q.choices):
            spoken = q.choices_say[i] if q.choices_say else c
            out.append(make("choice", i, ls.responder, c, spoken))
    return out


def _pick_voice(cfg: VoiceConfig, accent: str, gender: str, seed: str) -> str:
    pool = cfg.voices[accent][gender]
    return pool[int(hashlib.sha1(seed.encode()).hexdigest()[:8], 16) % len(pool)]


def clips_for_passage(p: Passage, cfg: VoiceConfig) -> list[Clip]:
    """長文の行ごとのクリップ。連続ものでは、同じ登場人物はどの話でも同じ声。"""
    voices = {n: _pick_voice(cfg, sp.accent, sp.gender, f"{p.series or p.id}|{n}") for n, sp in p.speakers.items()}
    styles = {n: cfg.style_for(sp.accent, p.kind) for n, sp in p.speakers.items()}
    return [
        Clip(clip_key(cfg.model, voices[ln.speaker], styles[ln.speaker], ln.spoken), "line", i, ln.speaker, ln.text,
             ln.spoken, voices[ln.speaker], styles[ln.speaker], cfg.model)
        for i, ln in enumerate(p.lines)
    ]


# 言い回しは、例文ごとに訛りと性別を変えて聞かせる
_PHRASE_CAST = [("us", "female"), ("uk", "male"), ("ca", "male"), ("au", "female"), ("us", "male"), ("uk", "female"),
                ("ca", "female"), ("au", "male")]


def clips_for_phrase(p: Phrase, cfg: VoiceConfig) -> list[Clip]:
    """言い回し → 例文の順のクリップ。言い回しは最初の例文と同じ声。"""
    pid = p.id or p.content_id()
    start = int(hashlib.sha1(pid.encode()).hexdigest()[:8], 16) % len(_PHRASE_CAST)

    def make(kind: str, index: int, cast: int, text: str, spoken: str) -> Clip:
        accent, gender = _PHRASE_CAST[(start + cast) % len(_PHRASE_CAST)]
        voice, style = _pick_voice(cfg, accent, gender, f"{pid}|{cast}"), cfg.style_for(accent, "phrase")
        return Clip(clip_key(cfg.model, voice, style, spoken), kind, index, f"{accent}-{gender}", text, spoken, voice, style, cfg.model)

    return [make("phrase", 0, 0, p.phrase, p.phrase_say or p.phrase)] + [
        make("example", i, i, ex.text, ex.spoken) for i, ex in enumerate(p.examples)
    ]


def clip_path(key: str) -> Path:
    return audio_dir() / f"{key}{AUDIO_EXT}"


def has_clip(key: str) -> bool:
    return clip_path(key).is_file()


# --------------------------------------------------------------------------- 音声の一覧と音声パック


class ClipInfo(BaseModel):
    """content/listening/audio.jsonl の 1 行。"""

    model_config = ConfigDict(extra="forbid")
    key: str
    sha256: str
    bytes: int
    ms: int
    pack: str | None = None
    voice: str | None = None
    model: str | None = None
    asr: float | None = None  # 音声認識の結果と台本の一致度（0〜1。`toeic listening asr`）


class PackInfo(BaseModel):
    """content/listening/packs.json の 1 件（GitHub Releases に置いた音声パック）。"""

    model_config = ConfigDict(extra="forbid")
    url: str
    sha256: str
    bytes: int
    clips: int


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def missing_packs(needed_keys: set[str], manifest: dict[str, ClipInfo]) -> dict[str, int]:
    """手元に無いクリップが入っている音声パック → そのパックから得られるクリップ数。"""
    out: dict[str, int] = {}
    for key in needed_keys:
        info = manifest.get(key)
        if info and info.pack and not has_clip(key):
            out[info.pack] = out.get(info.pack, 0) + 1
    return out


class FetchState:
    """画面から始めた音声パックのダウンロードの進み具合（1 度に 1 つだけ）。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.running = False
        self.done_bytes = 0
        self.total_bytes = 0
        self.message = ""
        self.error = ""

    def snapshot(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "done_bytes": self.done_bytes,
            "total_bytes": self.total_bytes,
            "message": self.message,
            "error": self.error,
        }


FETCH = FetchState()


def fetch_packs(
    packs: dict[str, PackInfo],
    manifest: dict[str, ClipInfo],
    names: list[str],
    state: FetchState | None = None,
    opener: Any = None,
) -> int:
    """音声パックをダウンロードして、ハッシュが一覧と一致するクリップだけを var/audio/ に置く。置いた数を返す。"""
    state = state or FetchState()
    opener = opener or urllib.request.urlopen
    dest = audio_dir()
    dest.mkdir(parents=True, exist_ok=True)
    state.total_bytes = sum(packs[n].bytes for n in names if n in packs)
    state.done_bytes = 0
    placed = 0
    for name in names:
        pack = packs.get(name)
        if pack is None:
            raise KeyError(f"音声パック {name} が packs.json にありません")
        state.message = f"{name} をダウンロードしています"
        with tempfile.TemporaryDirectory(prefix="toeic-audio-") as tmp:
            zpath = Path(tmp) / "pack.zip"
            h = hashlib.sha256()
            with opener(pack.url, timeout=60) as r, zpath.open("wb") as f:
                while chunk := r.read(1 << 16):
                    f.write(chunk)
                    h.update(chunk)
                    state.done_bytes += len(chunk)
            if h.hexdigest() != pack.sha256:
                raise ValueError(f"音声パック {name} が壊れています（ハッシュが一致しません）。もう一度試してください")
            with zipfile.ZipFile(zpath) as z:
                for zi in z.infolist():
                    # 一覧にあるクリップだけを、決まった名前で取り出す（パック内のパスは使わない）
                    stem = Path(zi.filename).name.removesuffix(AUDIO_EXT)
                    info = manifest.get(stem)
                    if zi.is_dir() or not KEY_RE.fullmatch(stem) or info is None or zi.file_size != info.bytes:
                        continue
                    data = z.read(zi)
                    if hashlib.sha256(data).hexdigest() != info.sha256:
                        continue
                    target = dest / f"{stem}{AUDIO_EXT}"
                    part = target.with_suffix(".part")
                    part.write_bytes(data)
                    part.replace(target)
                    placed += 1
    state.message = f"{placed} 個の音声を置きました"
    return placed


def build_pack(keys: list[str], out: Path) -> tuple[str, int]:
    """手元のクリップから音声パック（zip）を作る。(sha256, バイト数) を返す。"""
    out.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    # mp3 はもう圧縮されているので、zip では圧縮しない（展開を速く）
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as z:
        for key in sorted(keys):
            zi = zipfile.ZipInfo(f"{key}{AUDIO_EXT}", date_time=(2026, 1, 1, 0, 0, 0))
            z.writestr(zi, clip_path(key).read_bytes())
    out.write_bytes(buf.getvalue())
    return sha256_file(out), out.stat().st_size


def remove_partial_files() -> None:
    d = audio_dir()
    if d.is_dir():
        for p in d.glob("*.part"):
            p.unlink(missing_ok=True)


def copy_clip(src: Path, key: str) -> Path:
    dest = clip_path(key)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest)
    return dest


# --------------------------------------------------------------------------- 一覧の読み書き（教材を作る人用）


def manifest_path(content_dir: Path | None = None) -> Path:
    return (content_dir or config.CONTENT_DIR) / "listening" / "audio.jsonl"


def packs_path(content_dir: Path | None = None) -> Path:
    return (content_dir or config.CONTENT_DIR) / "listening" / "packs.json"


def write_manifest(manifest: dict[str, ClipInfo], content_dir: Path | None = None) -> Path:
    path = manifest_path(content_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for key in sorted(manifest):
            f.write(json.dumps(manifest[key].model_dump(exclude_none=True), ensure_ascii=False) + "\n")
    return path


def write_packs(packs: dict[str, PackInfo], content_dir: Path | None = None) -> Path:
    path = packs_path(content_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {k: packs[k].model_dump() for k in sorted(packs)}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def needed_clips(content: Any, statuses: tuple[str, ...] = ("approved",)) -> dict[str, Clip]:
    """出題する問題と聞く教材（長文・言い回し）に必要なクリップ（key → Clip）。"""
    out: dict[str, Clip] = {}
    if content.voices is None:
        return out
    for rec in content.lsets.values():
        if rec.set.status in statuses:
            for c in clips_for(rec.set, content.voices):
                out.setdefault(c.key, c)
    for ref, clips in content.extra_clips.items():
        if (content.passages.get(ref) or content.phrases[ref]).status in statuses:
            for c in clips:
                out.setdefault(c.key, c)
    return out
