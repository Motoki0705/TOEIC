---
name: enrich-lexicon
description: 英和辞書から自動で作った単語データを、サブエージェントで TOEIC 向けの意味・品詞・例文・派生語に補強する。学習中の語から優先する。「単語を補強して」「意味を直して」「/enrich-lexicon」で使う。
---

# 単語データの補強（サブエージェント）

引数: 語数（既定 40）

## 1. 対象の取得

```bash
B=$(uv run toeic batch-id enrich)
uv run toeic lexicon pending --limit 40 > var/gen/$B/pending.json
```

`pending.json` は学習中の語 → これから出題する語の順。空なら終了。特定のデッキだけ補強するときは `--deck ai` のように指定する（そのデッキの順位順）。

## 2. 補強（並列）

20 語ずつに分け、`toeic-lexicon-enricher` を 1 つのメッセージで並列に起動する。プロンプトには、担当分の JSON（pending.json の該当要素をそのまま）と出力先 `var/gen/$B/enrich-<k>.jsonl` を含める。

## 3. チェックと保存

```bash
cat var/gen/$B/enrich-*.jsonl > var/gen/$B/enrich.jsonl
uv run toeic lexicon check var/gen/$B/enrich.jsonl
uv run toeic lexicon apply var/gen/$B/enrich.jsonl $B
uv run toeic validate
```

エラーがあれば該当行を直す（既存の語義 id を消していないか、`.1` から連番かを確認）。

保存先は `content/lexicon/enrich/$B.jsonl`。自分の本（`book:*`）や自分で足した語にしかない語は `var/enrich/$B.jsonl`（git 管理外）に自動で分かれる。後のファイルほど優先されるので、同じ語を再補強した場合は新しいバッチが勝つ。

## 4. 確認と報告

`var/gen/$B/enrich.jsonl` から 5 語ほど選び、元の意味（pending.json）と補強後を並べてユーザーに見せる。品詞を直した語、意味を大きく変えた語（誤訳の修正）を挙げる。**コミットはユーザーに頼まれたときだけ。**
