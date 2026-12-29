# 自分の本の語リスト

自分で買った本の見出し語と番号を、本ごとのディレクトリに置きます。置き場所は **`var/books/`（git 管理外）** です。本の語リストは人によって違い、書籍の内容にもかかわるので、リポジトリには入れません。

```
var/books/<id>/
├── book.yaml   # id: mybook / title: 書名 / levels: [600点, 730点]（任意。レベルを易しい順に）
└── words.tsv   # タブ区切り。1 行目は見出し
```

`words.tsv` の列:

| 列 | 必須 | 内容 |
|---|---|---|
| `no` | ○ | 出題順（本の番号やページ順） |
| `lemma` | ○ | 見出し語 |
| `ja` | | 意味（空なら `uv run toeic book fill <id>` で英和辞書から補完） |
| `pos` | | 品詞（noun / verb / adj / adv / prep / conj / phrase …） |
| `level` | | 章やレベル（例: 600, 730） |
| `phrase`, `phrase_ja` | | 自分で書いたフレーズとその訳（任意） |

ひな形は `uv run toeic book init <id> --title "書名"` で作れます。

## 出題順とレベル

- 新しい語は `no` の小さい順に出ます。レベルの易しい順、同じレベルの中はページ順に番号を付ければ、レベル別に進みます。
- 見出し語と、派生語・関連語のように優先度が違う語は、本を 2 つに分けます（例: `mybook` と `mybook-sub`）。`book:*` は id の順に 1 冊ずつ出すので、`mybook` が終わってから `mybook-sub` に進みます。設定の出題順を `book:mybook+book:mybook-sub` にすると、同じ速さで混ぜて出します。
- レベルごとの進み具合は「学習状況」の単語の一覧に出ます。

## 意味と例文の補強

`/enrich-lexicon` で意味・例文・派生語を補強できます。公開の語彙（TSL など）にある語の補強は `content/lexicon/enrich/` に、自分の本にしかない語の補強は `var/enrich/`（git 管理外）に、`toeic lexicon apply` が自動で分けて保存します。

- 入れてよいのは自分で入力した見出し語・番号・意味だけです。本の例文・問題文・解説の全文は入れないでください。
- `var/` は git に入らないので、リポジトリを他の人と共有しても本の語リストは共有されません。バックアップは `var/` ごと取ってください。
- 以前の版で `content/books/<id>/` に置いていた場合は `mv content/books/<id> var/books/` で移してください（`toeic validate` が案内します）。
