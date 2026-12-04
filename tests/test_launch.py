"""導入・起動用のスクリプト（README の手順）が壊れていないかを確かめる。"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_start_bat_is_ascii_with_crlf():
    # cmd.exe は UTF-8 の日本語を読み違える（コメントの途中がコマンドとして実行された）ので ASCII だけにする
    data = (ROOT / "start.bat").read_bytes()
    assert data.isascii()
    assert b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")
    assert b"uv run --frozen --no-dev %PY_OPT% python -m toeic serve --open %*" in data


def test_start_bat_avoids_patterns_security_software_blocks():
    # ネットのスクリプトをそのまま実行しない（irm | iex）。Python は署名付きの python.org 版を使う
    data = (ROOT / "start.bat").read_text(encoding="ascii").lower()
    assert "iex" not in data.replace('"irm ... iex"', "")
    assert "install.ps1" not in data
    assert "https://www.nuget.org/api/v2/package/%py_package%/%py_version%" in data
    # 括弧の入ったフォルダー名（"TOEIC-main (1)" など）でも壊れないよう、パスを ( ) のブロックの中で展開しない
    assert "(\r\n" not in data and not any(line.rstrip().endswith("(") for line in data.splitlines())


def test_start_bat_python_matches_python_version():
    pinned = (ROOT / ".python-version").read_text(encoding="utf-8").strip()
    data = (ROOT / "start.bat").read_text(encoding="ascii")
    version = next(line.split("=", 1)[1].rstrip('"') for line in data.splitlines() if line.startswith('set "PY_VERSION='))
    assert version.startswith(pinned + ".") or version == pinned


def test_start_sh_uses_lf_and_passes_options():
    data = (ROOT / "start.sh").read_bytes()
    assert data.startswith(b"#!/bin/sh") and b"\r" not in data
    assert b'uv run --frozen --no-dev python -m toeic serve --open "$@"' in data


def test_python_version_is_pinned_within_requires_python():
    pinned = (ROOT / ".python-version").read_text(encoding="utf-8").strip()
    major, minor = (int(x) for x in pinned.split(".")[:2])
    assert (major, minor) >= (3, 12)


def test_python_m_toeic():
    # PC の起動時は python -m toeic serve --background で起動する（Windows は pythonw.exe）
    r = subprocess.run([sys.executable, "-m", "toeic", "serve", "--help"], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    assert "--background" in r.stdout
