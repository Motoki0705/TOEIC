"""リスニングの音声を Gemini TTS で作る（教材を作る人だけが使う。学習者は音声パックをダウンロードする）。

API キーは環境変数 GEMINI_API_KEY から読む（ファイルやログには書かない）。
音声は WAV で受け取り、ffmpeg で前後の無音を削って MP3（モノラル 48 kbps）にする。
"""

from __future__ import annotations

import base64
import json
import os
import random
import shutil
import subprocess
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
            detail = e.read().decode("utf-8", "replace").replace(key, "[KEY]")[:500]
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
    mp3 = to_mp3(wav)
    dest = audio.clip_path(clip.key)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(".part")
    part.write_bytes(mp3)
    part.replace(dest)
    info = ClipInfo(
        key=clip.key, sha256=audio.sha256_file(dest), bytes=dest.stat().st_size, ms=duration_ms(dest),
        voice=clip.voice, model=clip.model,
    )
    return info, usage


def make_clips(
    clips: list[Clip], workers: int = 4, progress: Callable[[int, int, Clip, str | None], None] | None = None
) -> tuple[list[ClipInfo], list[tuple[Clip, str]], dict[str, int]]:
    """複数のクリップを並列に作る。(作れたもの, 失敗したもの, 使ったトークン数)"""
    key = api_key()
    ffmpeg()
    done: list[ClipInfo] = []
    failed: list[tuple[Clip, str]] = []
    tokens = {"input": 0, "output": 0}
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {pool.submit(make_clip, c, key): c for c in clips}
        for n, fut in enumerate(as_completed(futures), start=1):
            c = futures[fut]
            try:
                info, usage = fut.result()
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


# --------------------------------------------------------------------------- 読み上げの確認（音声認識）

_NUM_WORDS = {
    "oh": "0", "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
    "eight": "8", "nine": "9", "ten": "10",
}


def _asr_words(s: str) -> list[str]:
    import re

    s = s.lower().replace("’", "'").replace("-", " ")
    return [_NUM_WORDS.get(w, w) for w in re.findall(r"[a-z0-9']+", s)]


def match_score(heard: str, *expected: str) -> float:
    """認識した英文と台本の一致度（語の並びの一致。0〜1）。台本の書き方（数字・語）の近いほうで測る。"""
    import difflib

    got = _asr_words(heard)
    best = 0.0
    for e in expected:
        want = _asr_words(e)
        if want:
            best = max(best, difflib.SequenceMatcher(None, got, want, autojunk=False).ratio())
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
