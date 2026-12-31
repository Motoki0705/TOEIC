# 聞く教材（長文・言い回し）の作り方

採点しない教材なので、正解を伏せた検証はしない。代わりに、取り込む前にオーケストレーターが**全文を読む**（英文の自然さ、和訳、話のつじつま、ラジオの事実、言い回しの説明）。

```bash
B=$(uv run toeic batch-id listen)
# 作成役が var/gen/$B/draft-<名前>.jsonl に書く（同時に 3 つまで）
uv run toeic listening add var/gen/$B/draft-<名前>.jsonl $B    # 確かめて content/listening/ に追加（1 行でも誤りがあれば何も書かない）
uv run toeic validate
```

## 作成役に渡すこと（共通）

- すべてオリジナル。本・テスト・Web の文章を写したり言い換えたりしない。
- 語彙は TOEIC 500〜650 点くらい。短くはっきりした文。声に出して自然なこと。
- 1 行 = 1 人が話す 1〜2 文（4〜28 語）。学習者がくり返す単位なので、1 行だけで意味が通ること。
- `text` に数字・記号（時刻・金額・部屋番号・%・$ など）があれば、行全体を語で書いた `say` を付ける。
- `ja` は自然な和訳。ト書き・効果音・絵文字は入れない。
- 訛りは us / uk / ca / au、性別は female / male。1 つの話の中で、訛りと性別の両方が同じ話し手を置かない。

## 長文（`passages/*.jsonl`）

```json
{"id": "<英小文字のスラッグ>", "kind": "story | talk", "series": "（連続もの）", "series_ja": "…", "episode": 1, "title": "…", "title_ja": "…", "blurb_ja": "結末を書かない紹介", "speakers": {"Name": {"accent": "us", "gender": "female"}}, "lines": [{"speaker": "Name", "text": "…", "say": "…", "ja": "…"}]}
```

- 連続もの以外は `series`・`series_ja`・`episode` を書かない。連続ものは全話で登場人物の名前・訛り・性別をそろえる。
- 1 話 330〜430 語（短い話は 220〜300 語）。次を聞きたくなること。推理ものは、時刻・金額・部屋番号など**聞き取れれば解ける手がかり**を使い、全話で矛盾がないか時系列を確かめる。短い話のオチは、前に出た事実から説明がつき、聞くだけで分かること（つづりの冗談は使わない）。
- ラジオ（`talk`）は、確かめた事実だけをプロンプトで渡し、それ以外の事実を書かせない。

## 言い回し（`phrases.jsonl`）

```json
{"scene": "request", "phrase": "Would you mind ~ing?", "phrase_say": "Would you mind waiting?", "ja": "〜していただけますか", "note_ja": "使う場面か、速い発音での聞こえ方", "examples": [{"text": "…", "hit": "text の中の、言い回しに当たる部分", "ja": "…"}, {"text": "…", "hit": "…", "ja": "…"}]}
```

- 場面（`scene`）: request 依頼・許可 / suggest 提案・誘い / schedule 予定・変更 / phone 電話・伝言 / meeting 会議・連絡 / shopping 買い物・注文 / travel 交通・旅行 / trouble 故障・トラブル / work 人事・仕事の分担 / reply 遠回しな応答。
- 今ある言い回し（`phrases.jsonl`）を渡して重ならないようにする。速いと聞き取りにくいか、単語からは意味がわかりにくい、数語のかたまりを選ぶ。
