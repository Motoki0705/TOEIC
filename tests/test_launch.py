"""導入・起動用のスクリプト（README の手順）が壊れていないかを確かめる。"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_start_bat_is_ascii_with_crlf():
    # cmd.exe は UTF-8 の日本語を読み違える（コメントの途中がコマンドとして実行された）ので ASCII だけにする
    data = (ROOT / "start.bat").read_bytes()
    assert data.isascii()
    assert b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")
    assert b"uv run --frozen --no-dev toeic serve --open %*" in data


def test_start_sh_uses_lf_and_passes_options():
    data = (ROOT / "start.sh").read_bytes()
    assert data.startswith(b"#!/bin/sh") and b"\r" not in data
    assert b'uv run --frozen --no-dev toeic serve --open "$@"' in data


def test_python_version_is_pinned_within_requires_python():
    pinned = (ROOT / ".python-version").read_text(encoding="utf-8").strip()
    major, minor = (int(x) for x in pinned.split(".")[:2])
    assert (major, minor) >= (3, 12)
