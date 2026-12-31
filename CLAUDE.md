# TOEIC Trainer — Claude Code 向けメモ

TOEIC の語彙（FSRS）と文法 Part 5（KC グラフ + Elo）の学習 Web アプリ。設計は `docs/design.md`。

## コマンド

利用者は `start.bat`（Windows）/ `sh start.sh`（Linux・macOS）で起動する（uv・Python の導入から起動まで。README）。

```bash
uv run toeic serve            # http://127.0.0.1:8000
uv run toeic validate         # 教材を変更したら必ず実行
uv run pytest -q              # テスト
uv run ruff check src tests
```

## 教材の生成はサブエージェントで行う（Claude API は使わない）

- 問題の追加: `/generate-items`（`cloze` で単語の例文穴埋め）
- 単語の補強: `/enrich-lexicon`
- リスニング: `/generate-listening`（聞くだけの長文・言い回しは `.claude/skills/generate-listening/material.md`。問題の作成・検証・取り込みと、Gemini TTS での音声・音声パック）
- 報告された問題: `/fix-flagged`

手順は `.claude/skills/*/SKILL.md`、各役割は `.claude/agents/*.md`。守ること:

- 作成役・補強役は `var/gen/<batch>/` にだけ書く。`content/items/` と `content/lexicon/enrich/` への追加は必ず `toeic items reconcile` / `toeic lexicon apply` を通す。
- 検証役（`toeic-item-verifier`）には **`toeic items blind` の出力だけ** をプロンプトで渡す。正解・解説・KC・作成役の報告は渡さない。
- 問題の id は問題文から決まる。出題済みの問題の stem・choices・answer は書き換えず、`toeic items set-status <id> retired` で取り下げて新規に追加する。
- 語義 id（`w.xxx.1`）は学習カードの id。消したり番号を詰めたりしない。
- リスニングの問題の id は発話の英文から決まり、設問の id は `<id>#<番号>`。出題済みの問題の発話・設問・選択肢・正解は書き換えず、`toeic listening set-status <id> retired` で取り下げて新規に追加する。
- Gemini の API キーは環境変数 `GEMINI_API_KEY` からだけ読む。表示したり、ファイル・ログ・コミットに書いたりしない。音声（`var/audio/`）はコミットせず、音声パック（GitHub Releases）で配る。
- `start.bat` は ASCII だけで書き、改行は CRLF にする（cmd.exe は UTF-8 の日本語を読み違えて、コメントの途中をコマンドとして実行する）。Windows で動かすので、ファイルの読み書きは必ず `encoding="utf-8"` を付ける。

## 触ってはいけないもの

- `var/toeic.db`（解答ログ）を直接編集しない。学習状態がおかしければ `uv run toeic rebuild`。
- `content/lexicon/{tsl,ngsl,nawl,ai}.jsonl` は `toeic import-open-data` の生成物。手で直さず、補強（enrich）で上書きする。`ai` の語を足すときは `content/lexicon/sources/ai.tsv` を直して作り直す。
- 書籍の文面（例文・問題文・解説）は入れない。入れてよいのは自分で入力した見出し語・番号・意味（`var/books/`）だけ。
- リポジトリは clone すればだれでも使える状態に保つ。個人のデータ（解答ログ・設定・自分の本の語リスト・自分で足す語・それらの補強 `var/enrich/`）は `var/`（git 管理外）に置き、`content/` やコードに個人の名前・パス・アカウントを書かない。

## コードの構成

- `src/toeic/engine/`: `listening.py`（リスニングの出題と採点）、`listen.py`（聞くだけの長文・言い回し・自分の英文。採点しない）、`vocab.py`（単語の出題と採点）、`formats.py`（単語の 12 の出題形式と、形式ごとの採点基準）、`grammar.py`（文法）、`srs.py`（FSRS）、`mastery.py`（Elo・習熟・優先度）、`apply.py`（解答 1 件を学習状態に反映。`rebuild` もこれを使う）
- `src/toeic/pipeline.py`: 生成計画と、サブエージェントの出力のチェック・取り込み（リスニングも）
- `src/toeic/audio.py`（クリップの割り当て・音声パック）、`src/toeic/tts.py`（Gemini TTS・ffmpeg・音声認識での確認）
- `src/toeic/web/`: FastAPI（画面は Jinja2、出題は JSON API）。正解は `pending` テーブルに置き、ブラウザには送らない
- 学習状態の変更は必ず `attempts` に記録 → `apply_attempt` で反映する（ログから再計算できるように）
- 派生テーブル（cards・kc_state・card_log など）の作り方を変えたら `store.DERIVED_VERSION` を上げる（起動時に自動で `rebuild` される）
- `src/toeic/web/views.py`: 画面用の集計（学習状況・教材の生成の現状）
- `src/toeic/netcheck.py`: 起動前の確認（セキュリティソフトが通信を止めている・ポートが使われている、を日本語で出す）
- `src/toeic/autostart.py`: PC の起動時に裏で起動する登録（Windows・WSL・Linux・macOS）。登録の有無は OS 側を正とする。テストは `conftest.py` の偽物に差し替わるので、本物の登録には触れない（触るテストを書かない）
