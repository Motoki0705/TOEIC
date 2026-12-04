# 単語データの出典とライセンス

`content/lexicon/tsl.jsonl`・`ngsl.jsonl`・`nawl.jsonl` は、次のデータを加工して作成しています（`uv run toeic import-open-data`）。

| データ | 出典 | ライセンス |
|---|---|---|
| TOEIC Service List (TSL) 1.2 | Browne, C., & Culligan, B. (2016). The TOEIC Service List. https://www.newgeneralservicelist.com/ | CC BY-SA 4.0 |
| New General Service List (NGSL) 1.2 | Browne, C., Culligan, B., & Phillips, J. (2013). The New General Service List. https://www.newgeneralservicelist.com/ | CC BY-SA 4.0 |
| New Academic Word List (NAWL) 1.2 | Browne, C., Culligan, B., & Phillips, J. (2013). The New Academic Word List. https://www.newgeneralservicelist.com/ | CC BY-SA 4.0 |
| EJDict-hand（英和辞書） | https://github.com/kujirahand/EJDict（コミット b27d95fb425833258bc4017896cfc941c68c0183） | CC0 1.0（パブリックドメイン） |

- 加工内容: 見出し語・頻度順位・活用形を TSL / NGSL / NAWL から、日本語の訳語を EJDict から抽出し、品詞を推定しました（NAWL は、NAWL に付属する英語の定義・品詞・日本語訳を使っています）。`content/lexicon/enrich/` の補強データ（サブエージェント作成）で意味・例文などを上書きしています。
- `content/lexicon/ai.jsonl` は、このリポジトリで作った語リスト `content/lexicon/sources/ai.tsv`（AI 研究・ソフトウェア開発の語）から作成しています。参考の訳（`ref_ja`）は EJDict のものです。
- ShareAlike の条件により、これらのファイルとその改変物を配布する場合は CC BY-SA 4.0 で提供してください。
- TOEIC は ETS の登録商標です。TSL は ETS の公認・承認を受けたものではありません。
