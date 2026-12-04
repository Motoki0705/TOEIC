"""リスニングの音声を Gemini TTS で作る（教材を作る人だけが使う。学習者は音声パックをダウンロードする）。

API キーは環境変数 GEMINI_API_KEY から読む（ファイルやログには書かない）。
音声は WAV で受け取り、ffmpeg で前後の無音を削って MP3（モノラル 48 kbps）にする。
"""

from __future__ import annotations

import base64
import json
import os
import random
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from toeic import audio
from toeic.audio import Clip, ClipInfo

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
BITRATE = "48k"
# 前後の無音を削る（発話の間は再生側で入れる）。冒頭は少しだけ残す
TRIM = (
    "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.08,"
    "areverse,silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.15,areverse"
)


class TTSError(RuntimeError):
    pass


class QuotaExceeded(TTSError):
    """1 日のリクエスト数の上限に達した（待っても今日は作れない）。"""


def api_key() -> str:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        raise TTSError(
            "環境変数 GEMINI_API_KEY が空です。Google AI Studio の API キーを設定してから実行してください"
            "（例: source ~/.config/gemini-api/credentials.env）"
        )
    return key


def request_body(text: str, voice: str, style: str) -> dict[str, Any]:
    return {
        "contents": [{"role": "user", "parts": [{"text": text, "speechMetadata": {"style": style}}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"voice": voice}},
            "responseFormat": {"audio": {"mimeType": "AUDIO_WAV"}},
        },
    }


def synthesize(clip: Clip, key: str, retries: int = 5, opener: Callable[..., Any] | None = None) -> tuple[bytes, dict]:
    """1 つの発話を WAV で返す。(WAV, usageMetadata)。混んでいるとき（429・5xx）は待って再試行する。"""
    opener = opener or urllib.request.urlopen
    body = json.dumps(request_body(clip.spoken, clip.voice, clip.style), ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        API.format(model=clip.model), data=body, headers={"x-goog-api-key": key, "Content-Type": "application/json"}
    )
    for attempt in range(retries + 1):
        try:
            with opener(req, timeout=120) as r:
                res = json.load(r)
            break
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace").replace(key, "[KEY]")
            if e.code == 429 and "per_day" in detail.lower().replace("perday", "per_day"):
                raise QuotaExceeded(detail[:500]) from None
            detail = detail[:500]
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(min(60, 2**attempt * 2) + random.random())
                continue
            raise TTSError(f"HTTP {e.code}: {detail}") from None
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < retries:
                time.sleep(2**attempt + random.random())
                continue
            raise TTSError(f"通信エラー: {e}") from None
    parts = (res.get("candidates") or [{}])[0].get("content", {}).get("parts", [])
    data = [p["inlineData"]["data"] for p in parts if p.get("inlineData", {}).get("data")]
    if len(data) != 1:
        raise TTSError(f"音声が 1 つ返りませんでした（{json.dumps(res, ensure_ascii=False)[:300]}）")
    return base64.b64decode(data[0], validate=True), res.get("usageMetadata", {})


def ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise TTSError("ffmpeg が見つかりません（音声を MP3 にするのに使います）。sudo apt install ffmpeg などで入れてください")
    return exe


def to_mp3(wav: bytes) -> bytes:
    """前後の無音を削って MP3（モノラル）にする。"""
    proc = subprocess.run(
        [ffmpeg(), "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-af", TRIM,
         "-ac", "1", "-codec:a", "libmp3lame", "-b:a", BITRATE, "-f", "mp3", "pipe:1"],
        input=wav, capture_output=True, check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise TTSError(f"ffmpeg で変換できませんでした: {proc.stderr.decode('utf-8', 'replace')[:300]}")
    return proc.stdout


def duration_ms(path: Path) -> int:
    exe = shutil.which("ffprobe")
    if not exe:
        raise TTSError("ffprobe が見つかりません（ffmpeg と一緒に入ります）")
    out = subprocess.run(
        [exe, "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    return round(float(out) * 1000)


def make_clip(clip: Clip, key: str) -> tuple[ClipInfo, dict]:
    """1 つのクリップを作って var/audio/ に置く。"""
    wav, usage = synthesize(clip, key)
    return save_clip(clip, wav), usage


def save_clip(clip: Clip, wav: bytes) -> ClipInfo:
    """TTS が返した WAV を MP3 にして var/audio/ に置く。"""
    mp3 = to_mp3(wav)
    dest = audio.clip_path(clip.key)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(".part")
    part.write_bytes(mp3)
    part.replace(dest)
    return ClipInfo(
        key=clip.key, sha256=audio.sha256_file(dest), bytes=dest.stat().st_size, ms=duration_ms(dest),
        voice=clip.voice, model=clip.model,
    )


class _Skipped(Exception):
    pass


def make_clips(
    clips: list[Clip],
    workers: int = 4,
    progress: Callable[[int, int, Clip, str | None], None] | None = None,
    key: str | None = None,
) -> tuple[list[ClipInfo], list[tuple[Clip, str]], dict[str, int]]:
    """複数のクリップを並列に作る。(作れたもの, 失敗したもの, 使ったトークン数)

    1 日の上限に達したら残りは送らずに止める（tokens["quota"] = 1。残りは failed に入らない）。
    """
    key = key or api_key()
    ffmpeg()
    done: list[ClipInfo] = []
    failed: list[tuple[Clip, str]] = []
    tokens = {"input": 0, "output": 0, "quota": 0}
    stop = threading.Event()

    def one(c: Clip) -> tuple[ClipInfo, dict]:
        if stop.is_set():
            raise _Skipped
        try:
            return make_clip(c, key)
        except QuotaExceeded:
            stop.set()
            raise

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {pool.submit(one, c): c for c in clips}
        for n, fut in enumerate(as_completed(futures), start=1):
            c = futures[fut]
            try:
                info, usage = fut.result()
            except _Skipped:
                continue
            except QuotaExceeded:
                tokens["quota"] = 1
                continue
            except Exception as e:  # 1 つ失敗しても残りは続ける
                failed.append((c, str(e)))
                if progress:
                    progress(n, len(clips), c, str(e))
                continue
            done.append(info)
            tokens["input"] += int(usage.get("promptTokenCount", 0) or 0)
            tokens["output"] += int(usage.get("candidatesTokenCount", 0) or 0)
            if progress:
                progress(n, len(clips), c, None)
    return done, failed, tokens


# --------------------------------------------------------------------------- Batch API（半額。結果は 24 時間以内）

BASE = "https://generativelanguage.googleapis.com/v1beta/"
BATCH_NAME_RE = re.compile(r"batches/[A-Za-z0-9_-]+")
DONE_STATES = {"JOB_STATE_SUCCEEDED", "BATCH_STATE_SUCCEEDED"}
FAILED_STATES = {"JOB_STATE_FAILED", "BATCH_STATE_FAILED", "JOB_STATE_CANCELLED", "BATCH_STATE_CANCELLED",
                 "JOB_STATE_EXPIRED", "BATCH_STATE_EXPIRED"}


def _call(resource: str, key: str, payload: dict | None = None, timeout: int = 300, opener: Callable[..., Any] | None = None) -> dict:
    opener = opener or urllib.request.urlopen
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + resource, data=data, headers={"x-goog-api-key": key, "Content-Type": "application/json"})
    try:
        with opener(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace").replace(key, "[KEY]")[:800]
        raise TTSError(f"HTTP {e.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise TTSError(f"通信エラー: {e}") from None


def batch_payload(clips: list[Clip], display_name: str) -> dict[str, Any]:
    models = {c.model for c in clips}
    if len(models) != 1:
        raise TTSError(f"1 つのバッチには 1 つのモデルのクリップだけを入れます（{sorted(models)}）")
    return {"batch": {
        "displayName": display_name,
        "inputConfig": {"requests": {"requests": [
            {"metadata": {"key": c.key}, "request": request_body(c.spoken, c.voice, c.style)} for c in clips
        ]}},
    }}


def submit_batch(clips: list[Clip], display_name: str, key: str, opener: Callable[..., Any] | None = None) -> str:
    """クリップをまとめて 1 つのバッチとして投入し、ジョブ名（batches/...）を返す。"""
    job = _call(f"models/{clips[0].model}:batchGenerateContent", key, batch_payload(clips, display_name), opener=opener)
    name = str(job.get("name", ""))
    if not BATCH_NAME_RE.fullmatch(name):
        raise TTSError(f"バッチのジョブ名が返りませんでした（{json.dumps(job, ensure_ascii=False)[:300]}）")
    return name


def get_batch(name: str, key: str, opener: Callable[..., Any] | None = None) -> dict:
    if not BATCH_NAME_RE.fullmatch(name):
        raise TTSError(f"ジョブ名の形が違います: {name}")
    return _call(name, key, opener=opener)


def batch_state(job: dict) -> str:
    return str(job.get("metadata", {}).get("state", "") or ("JOB_STATE_FAILED" if job.get("error") else ""))


def batch_results(job: dict, keys: list[str]) -> list[tuple[str, bytes | None, dict, str | None]]:
    """終わったバッチの結果を (クリップの key, WAV か None, usageMetadata, エラー) の並びにする。

    結果に metadata.key があればそれで、無ければ投入した順で対応させる。
    """
    output = job.get("response") or job.get("metadata", {}).get("output") or {}
    output = output.get("output", output)
    inline = output.get("inlinedResponses", {})
    rows = inline if isinstance(inline, list) else inline.get("inlinedResponses", [])
    out = []
    for i, row in enumerate(rows):
        k = (row.get("metadata") or {}).get("key") or (keys[i] if i < len(keys) else None)
        if k not in keys:
            continue
        if row.get("error"):
            out.append((k, None, {}, json.dumps(row["error"], ensure_ascii=False)[:300]))
            continue
        res = row.get("response", {})
        parts = (res.get("candidates") or [{}])[0].get("content", {}).get("parts", [])
        data = [p["inlineData"]["data"] for p in parts if p.get("inlineData", {}).get("data")]
        if len(data) != 1:
            out.append((k, None, {}, "音声が 1 つ返りませんでした"))
            continue
        out.append((k, base64.b64decode(data[0], validate=True), res.get("usageMetadata", {}), None))
    return out


# --------------------------------------------------------------------------- 読み上げの確認（音声認識）

_NUM_WORDS = {
    w: str(i) for i, w in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
        "seventeen eighteen nineteen".split()
    )
} | {"oh": "0"} | {w: str(10 * i) for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), start=2)}


_CONTRACTIONS = [
    (r"\bwon't\b", "will not"), (r"\bcan't\b", "can not"), (r"\bcannot\b", "can not"), (r"n't\b", " not"),
    (r"'re\b", " are"), (r"'ll\b", " will"), (r"'ve\b", " have"), (r"'d\b", " would"), (r"\bi'm\b", "i am"),
    (r"\b(it|that|there|here|what|where|who|he|she|let)'s\b", r"\1 is"),
]
# 英米のつづりの違い（両方に同じ置き換えをするので、ほかの語が変わっても比べるのには困らない）
_SPELLING = [(r"our\b", "or"), (r"ours\b", "ors"), (r"tre\b", "ter"), (r"tres\b", "ters"), (r"is(e|ed|es|ing|ation)\b", r"iz\1"),
             (r"ys(e|ed|es|ing)\b", r"yz\1"), (r"ll(ed|ing)\b", r"l\1"), (r"ogue\b", "og")]


def _asr_words(s: str) -> list[str]:
    s = s.lower().replace("’", "'").replace("-", " ")
    s = re.sub(r"(?<=\d)[:.,](?=\d)", "", s)  # 8:45・8.45・1,200 → 845・1200
    for a, b in _CONTRACTIONS:
        s = re.sub(a, b, s)
    words: list[str] = []
    for w in re.findall(r"[a-z0-9']+", s):
        if w in _NUM_WORDS:
            w = _NUM_WORDS[w]
        else:
            for a, b in _SPELLING:
                w = re.sub(a, b, w)
        # 数詞を数字に: forty five → 45、nine fifteen → 915（8:45・9.15 と同じ形）
        if w.isdigit() and words and words[-1].isdigit():
            prev = words[-1]
            if len(w) == 1 and len(prev) >= 2 and prev.endswith("0"):
                words[-1] = prev[:-1] + w
            else:
                words[-1] = prev + w
            continue
        words.append(w)
    return words


def match_score(heard: str, *expected: str) -> float:
    """認識した英文と台本の一致度（語の並びの一致。0〜1）。台本の書き方（数字・語）の近いほうで測る。"""
    import difflib

    got = _asr_words(heard)
    best = 0.0
    for e in expected:
        want = _asr_words(e)
        if want:
            words = difflib.SequenceMatcher(None, got, want, autojunk=False).ratio()
            # 語の区切りの違い（self-checkout line / self-check outline）は文字の並びで比べる
            chars = difflib.SequenceMatcher(None, "".join(got), "".join(want), autojunk=False).ratio()
            best = max(best, words, chars)
    return best


def decode_16k(path: Path) -> Any:
    import numpy as np

    raw = subprocess.run(
        [ffmpeg(), "-loglevel", "error", "-i", str(path), "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
        capture_output=True, check=True,
    ).stdout
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768


def asr_check(clips: list[Clip], model_name: str = "base.en", progress: Callable[[int, int], None] | None = None) -> list[tuple[Clip, str, float]]:
    """クリップを音声認識して、台本との一致度を返す。faster-whisper が必要（CPU で動く）。"""
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise TTSError(
            "faster-whisper が入っていません。uv run --with faster-whisper toeic listening asr のように実行してください"
        ) from None
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    out = []
    for n, c in enumerate(clips, start=1):
        segs, _ = model.transcribe(decode_16k(audio.clip_path(c.key)), language="en", beam_size=5, vad_filter=False)
        heard = " ".join(seg.text.strip() for seg in segs)
        out.append((c, heard, match_score(heard, c.spoken, c.text)))
        if progress:
            progress(n, len(clips))
    return out
