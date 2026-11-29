#!/bin/sh
# TOEIC Trainer を起動する（Linux / macOS）。使い方: sh start.sh [--port 8001] [--host 0.0.0.0]
# 初回だけ uv（Python とライブラリを管理するツール）を入れ、uv が Python と必要なライブラリを自動で用意する。
# 2 回目以降も同じコマンドで起動する。Python を先に入れておく必要はない。
set -eu
cd "$(dirname "$0")"

UV_BIN_DIR="${UV_INSTALL_DIR:-$HOME/.local/bin}"
export PATH="$UV_BIN_DIR:$HOME/.local/bin:$HOME/.cargo/bin:$PATH"

if ! command -v uv >/dev/null 2>&1; then
  echo "uv をインストールしています（初回のみ）..."
  if command -v curl >/dev/null 2>&1; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
  elif command -v wget >/dev/null 2>&1; then
    wget -qO- https://astral.sh/uv/install.sh | sh
  else
    echo "curl か wget が必要です。どちらかをインストールしてから、もう一度実行してください。" >&2
    exit 1
  fi
fi

echo "準備しています（初回は Python とライブラリのダウンロードで数分かかります）..."
exec uv run --frozen --no-dev toeic serve --open "$@"
