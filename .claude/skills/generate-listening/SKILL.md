---
name: generate-listening
description: リスニングの問題（短い文・書き取り・Part 2 応答・Part 3 会話・Part 4 説明文）を、作成役と検証役のサブエージェントで作って content/listening/sets/ に追加し、Gemini TTS で音声を作って音声パック（GitHub Releases）で配る。「リスニングの問題を作って」「リスニングを増やして」「/generate-listening」で使う。
---

# リスニングの問題と音声の生成

Claude API は使わない。このセッション（オーケストレーター）が計画を立て、`toeic-listening-writer` に台本と設問を書かせ、`toeic-listening-verifier` に**正解を伏せて**解かせ、一致した問題だけを取り込む。そのあと音声を作る。

設計（決まっていること）:

- 種類は 5 つ。易しい順に `lc_short`（1 文の意味、日本語の選択肢）→ `lc_dictation`（書き取り）→ `part2`（応答 3 択、音声だけ）→ `part3`（会話 + 設問 3）→ `part4`（説明文 + 設問 3）。
- 技能は `content/listening/skills.yaml`（16 個、前提関係あり）。設問ごとに 1 つの技能を付ける。
- 難しさは、種類・`difficulty_prior`（-2〜2）・訛り（米・加は易しめ、英・豪は難しめ）・言い換えの大きさ・3 人の会話で付ける。学習者は再生の速さ（0.8〜1.2×）と聞き直しの可否を設定で変えられる。
- 数字・記号は `say`（読み上げ用）に語で書く（TTS の読み違いで正解が変わらないように）。

問題を解かずに聞くだけの**長文**（連続ドラマ・短い話・ラジオ）と**言い回し**を頼まれたら、1〜5 の代わりに [material.md](material.md) の手順で作り、6 から続ける。

引数: なし（不足している技能を補う）／ 種類（例 `part3`）／ 数字（作る音声の数の目安）

## 1. 計画

```bash
uv run toeic listening plan          # 技能ごとの設問数・未出題数・不足数（目安は未出題 10 問）
B=$(uv run toeic batch-id listening)
```

不足している技能から、作成役 1 つあたり 1 種類・40〜55 問（Part 3・4 は 12〜15 セット）で割り振る。難しさは 易 35%・ふつう 40%・難 25% を基本に、学習状況（`/progress` のリスニングの技能）で調整する。

## 2. 作成

作成役へのプロンプトに含めるもの: `.claude/agents/toeic-listening-writer.md` を読んで従うこと、出力先 `var/gen/$B/draft-<名前>.jsonl`、種類・数・技能の内訳・難しさの配分・場面（ジョブごとに重ならないように分ける）・訛りの配分、`uv run toeic listening check` でエラーを 0 にすること。

Codex CLI で動かすときは `codex exec -s workspace-write`（リポジトリで）、同時に 3 つまで。

## 3. 結合とチェック

```bash
cat var/gen/$B/draft-*.jsonl > var/gen/$B/draft.jsonl
uv run toeic listening check var/gen/$B/draft.jsonl
```

エラーの行は削除するか直す。**blind の前に draft.jsonl を確定させる**（行番号が検証結果の照合キー）。

## 4. 検証（正解を伏せる）

```bash
uv run toeic listening blind var/gen/$B/draft.jsonl var/gen/$B/blind.jsonl
```

`blind.jsonl` を 40 問ずつ（Part 3・4 は 20 セットずつ）`toeic-listening-verifier` に**プロンプトへ直接貼って**渡す（Codex なら空のフォルダーで `-s read-only`）。正解・解説・技能・和訳・作成役の報告は渡さない。返った JSONL をまとめて `var/gen/$B/verdict.jsonl` に書く（`n` はそのまま）。

## 5. 取り込み

```bash
uv run toeic listening reconcile var/gen/$B/draft.jsonl var/gen/$B/verdict.jsonl $B
uv run toeic validate
```

合格条件: 全設問で 検証役の答え = 想定の正解、`unique`、`confidence >= 3`、問題全体が `natural`。不合格は `var/gen/$B/rejected.jsonl` に理由つきで残る。

## 6. 音声

```bash
set -a; source ~/.config/gemini-api/credentials.env; set +a   # GEMINI_API_KEY（表示しない・書き出さない）
uv run toeic listening audio --dry-run      # 作るクリップの数
uv run toeic listening batch-submit         # Batch API に 80 個ずつ投入（半額。var/gen/tts-batches.json に控える）
uv run toeic listening batch-collect        # 終わったものを受け取る。結果待ちが 0 になるまで、時間をおいて繰り返す
uv run --with faster-whisper toeic listening asr --redo   # 音声認識で読み違いを探す（消したものは batch-submit で作り直す）
```

数個だけ急いで作るときは `uv run toeic listening audio`（1 つずつすぐ作る。無料枠ではモデルごとに 1 日 100 リクエストまでで、上限に当たると止まる）。

モデル・声・話し方の指示は `content/listening/voices.yaml`。asr で読み違いとされたものと、数問を実際に聞いて、不自然な間がないか確かめる（おかしい問題は `toeic listening set-status <id> flagged`）。

## 7. 配布

```bash
uv run toeic listening pack audio-YYYYMMDD    # 新しいクリップを zip に。packs.json と audio.jsonl を更新
gh release create audio-YYYYMMDD var/gen/packs/audio-YYYYMMDD.zip --repo <owner/name> --title audio-YYYYMMDD --notes 'リスニングの音声（AI で生成）'
```

`content/listening/`（sets・audio.jsonl・packs.json）をコミットする。学習者はリスニングの画面の「音声をダウンロード」か `uv run toeic listening fetch` で音声を取る（ハッシュを確かめてから置く）。

## 8. 報告

追加した問題数（種類・技能ごと）、不合格の数と主な理由、作った音声の数と長さ・使ったトークン、公開した音声パックを簡潔に報告する。
