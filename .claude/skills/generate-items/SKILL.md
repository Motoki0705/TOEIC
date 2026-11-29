---
name: generate-items
description: 学習状況から不足している TOEIC 問題（Part 5 文法、または単語の例文穴埋め）を計算し、作成役と検証役のサブエージェントで作って content/items/ に追加する。「問題を作って」「文法問題を増やして」「/generate-items」「/generate-items cloze」で使う。
---

# 問題の生成（サブエージェント）

Claude API は使わない。このセッション（オーケストレーター）が計画を立て、`toeic-item-writer` に書かせ、`toeic-item-verifier` に**正解を伏せて**解かせ、一致した問題だけを取り込む。

引数: なし（文法）／ `cloze`（単語の例文穴埋め）／ KC id（その KC だけ）／ 数字（1 KC あたりの問題数、既定 8）

## 1. 計画

```bash
uv run toeic gen-plan --max-kcs 6
B=$(uv run toeic batch-id grammar)   # cloze のときは batch-id cloze。var/gen/$B/ ができる
```

- 文法: `grammar` 配列の上位（優先度順）を使う。各要素の `need`（不足数）と `suggested_difficulty` を見る。1 KC あたり `min(need, 8)` 問。
- cloze: `vocab_cloze` 配列の語（最大 30 語）。1 語 1〜2 問。
- 計画が空なら「足りています」と報告して終了。

## 2. 作成（並列）

KC ごと（cloze は 10 語ずつ）に `toeic-item-writer` を **1 つのメッセージで並列に** 起動する。プロンプトに含めるもの:

- 出力先: `var/gen/$B/draft-<kc または連番>.jsonl`
- 種類（`part5_grammar` / `vocab_cloze`）と問題数
- 文法: KC の id・name・summary・tips（`content/grammar/kc_graph.yaml` から）、`suggested_difficulty`、正解の番号を散らすこと
- cloze: 語義 id・lemma・pos・ja の一覧
- 重複回避用に、既存の問題文（`content/items/grammar/<kc>.jsonl` の stem）を最大 15 件

## 3. 結合とチェック

```bash
cat var/gen/$B/draft-*.jsonl > var/gen/$B/draft.jsonl
uv run toeic items check var/gen/$B/draft.jsonl
```

エラーの行は削除するか自分で直す（削除したら check をやり直す。行番号が検証結果の照合キーになるので、**blind の前に draft.jsonl を確定させる**）。

## 4. 検証（正解を伏せる）

```bash
uv run toeic items blind var/gen/$B/draft.jsonl var/gen/$B/blind.jsonl
```

`blind.jsonl` の中身を読み、20 問ずつ `toeic-item-verifier` に**プロンプトへ直接貼って**渡す（並列可）。プロンプトには「渡した問題だけを解き、ファイルは開かないこと」と書く。KC 名・正解・解説・作成役の報告は渡さない。

各検証役が返した JSONL をまとめて `var/gen/$B/verdict.jsonl` に書く（`n` は blind.jsonl の `n` のまま）。

## 5. 取り込み

```bash
uv run toeic items reconcile var/gen/$B/draft.jsonl var/gen/$B/verdict.jsonl $B
uv run toeic validate
```

合格条件: 検証役の答え = 想定の正解、`unique`、`natural`、`confidence >= 3`。不合格は `var/gen/$B/rejected.jsonl` に理由つきで残る。

不合格が多い KC（半分以上）があれば、理由を添えて作成役にもう一度だけ書き直させ、手順 3〜5 を新しいバッチで繰り返してよい。

## 6. 報告

追加した問題数（KC ごと）、不合格の数と主な理由、`git status` で変わったファイルを簡潔に報告する。Web アプリは教材ファイルの変更を自動で読み直すので再起動は不要。**コミットはユーザーに頼まれたときだけ。**
