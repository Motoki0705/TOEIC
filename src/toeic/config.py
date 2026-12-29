"""パスと時刻まわりの設定。"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(os.environ.get("TOEIC_ROOT", Path(__file__).resolve().parents[2]))
CONTENT_DIR = Path(os.environ.get("TOEIC_CONTENT", ROOT / "content"))
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
# 自分だけのデータ（git 管理外）。リポジトリ（content/ など）には、誰が使っても同じ教材だけを入れる。
#   var/toeic.db      … 解答ログ・学習状態・設定・報告した問題
#   var/books/<id>/   … 自分の本の語リスト
#   var/custom.yaml   … 自分で足す語
#   var/enrich/       … 自分の本・自分で足した語だけの補強
#   var/gen/          … 教材の生成中の作業ファイル（消してよい）
VAR_DIR = Path(os.environ.get("TOEIC_VAR", ROOT / "var"))
GEN_DIR = VAR_DIR / "gen"
DB_PATH = Path(os.environ.get("TOEIC_DB", VAR_DIR / "toeic.db"))

TZ = ZoneInfo(os.environ.get("TOEIC_TZ", "Asia/Tokyo"))
# 1 日の区切り（Anki と同じく深夜 4 時）。夜更かしして 0 時を回っても「同じ日」として扱う。
DAY_START_HOUR = 4


def utcnow() -> datetime:
    return datetime.now(UTC)


def study_day(at: datetime) -> str:
    """学習日（ローカル時刻で DAY_START_HOUR 区切り）を YYYY-MM-DD で返す。"""
    local = at.astimezone(TZ) - timedelta(hours=DAY_START_HOUR)
    return local.date().isoformat()


def study_day_start(at: datetime) -> datetime:
    """at が属する学習日の開始時刻（UTC）。"""
    local = at.astimezone(TZ) - timedelta(hours=DAY_START_HOUR)
    start_local = datetime(local.year, local.month, local.day, DAY_START_HOUR, tzinfo=TZ)
    return start_local.astimezone(UTC)
