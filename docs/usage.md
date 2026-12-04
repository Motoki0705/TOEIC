# 使い方

導入と起動は [README](../README.md) を見てください。

## できること

- **単語**: TSL（TOEIC Service List）・NGSL の約 4,000 語、論文に多い学術語（NAWL 約 950 語）、AI 研究・ソフトウェア開発の語（約 760 語）、または自分の本の語リストを、FSRS による間隔反復で出題します。1 日の上限はありません。意味がわかる → 英語が出てくる → 文の中で使える、の 3 段階を、4 択・○×・文字の並べ替え・スペル入力・聞き取り・例文の穴埋め・派生語など 12 の形式で、定着に合わせて出し分けます。
- **文法**: Part 5 の判断ルールを 36 項目に分け、前提関係と習熟度の推定から「今やるべき項目」の問題を、正答率 7 割前後になる難しさで出題します（「設定」の「文法の難しさ」で 8 割・6 割にも変えられます）。診断テストと、習熟した項目の復習にも対応しています。
- **学習状況**: 単語の段階と文法の予測正答率の推移、解答数、形式ごとの正答率、苦手な語、単語ごと・文法項目ごとの習熟度を 1 つの画面で見られます。
- **教材の生成**: Claude Code のサブエージェントが問題を作ります（API キーは不要）。

## PC の起動時に起動する

最初にホーム画面を開いたときに聞かれます。あとから「設定」→「起動と終了」で変えられます。オンにすると、ログインしたときに `python -m toeic serve --background` が裏で起動します（ブラウザは開かず、ログは `var/server.log`）。登録先は OS ごとに次のとおりです。

| OS | 登録先 |
|---|---|
| Windows | スタートアップ（`HKCU\Software\Microsoft\Windows\CurrentVersion\Run` の「TOEIC Trainer」。`pythonw.exe` で起動するので黒い画面は出ない） |
| WSL | Windows 側の同じ場所。`wslg.exe` で WSL の中のアプリを起動する（ウィンドウは出ない） |
| Linux | `~/.config/autostart/toeic-trainer.desktop`（デスクトップ環境にログインしたとき） |
| macOS | `~/Library/LaunchAgents/local.toeic-trainer.plist` |

- 登録は、そのとき動いているアプリのフォルダー・ポートで行います。別のフォルダー（更新した新しいフォルダーなど）から start で起動すると、登録もそのフォルダーに切り替わります。
- 裏で動いているアプリは「設定」→「TOEIC Trainer を終了する」で止められます。
- コマンドでも変えられます: `uv run toeic autostart status` / `on` / `off`（`--port` で別のポートを指定）

## 教材を増やす（Claude Code）

このフォルダで [Claude Code](https://claude.com/claude-code) を開いて実行します。何が足りないか・次にどれを実行すればよいかは、アプリの「教材の生成」画面に出ます。

| コマンド | 内容 |
|---|---|
| `/generate-items` | 不足している文法項目の Part 5 問題を作る |
| `/generate-items cloze` | 覚えた単語の例文穴埋め問題を作る |
| `/enrich-lexicon` | 自動で付けた意味・品詞を TOEIC 向けに直し、例文・派生語を加える |
| `/fix-flagged` | 解答画面で報告した問題を直す |

作った教材は `content/` に追加され、起動中のアプリがそのまま読み込みます。コミットして共有すれば、他の人も同じ問題を使えます（学習の記録や設定は含まれません）。

## 自分の本の単語を使う

```bash
uv run toeic book init kinfre --title "金のフレーズ"
# var/books/kinfre/words.tsv に番号と見出し語を入力（意味は空でもよい）
uv run toeic book fill kinfre    # 空欄の意味・品詞を英和辞書から補完
```

設定画面の「単語の出題順」の先頭を `book:*` にすると、本の番号順に出題されます。書き方は [books.md](books.md) を見てください。本の例文や問題文は入力しないでください。

## 単語の出題順（デッキ）

「設定」の「単語の出題順」に、新しい語を出すデッキを優先順にカンマ区切りで書きます。

| デッキ | 中身 |
|---|---|
| `tsl` | TOEIC 頻出語（約 1,200 語） |
| `ngsl` | 基礎語（約 2,800 語） |
| `nawl` | 論文に多い学術語（約 950 語。TSL と重なる語は TSL の意味で出ます） |
| `ai` | AI 研究の論文・ソフトウェア開発の語（約 760 語） |
| `custom` / `book:<id>` / `book:*` | 自分で足した語 / 自分の本の語（`book:*` は本すべて） |

`tsl+ai+nawl` のように `+` でつなぐと、同じ順位で交互に出します。各デッキを同じ割合ずつ進めるので、すでに進んでいるデッキに新しいデッキを足すと、追いつくまでは新しいデッキの語が多めに出ます。知っている語は「知っている」を押せば、長い間隔の復習に回ります。

例: `book:*, custom, tsl+ai+nawl`

`uv` は start.bat / start.sh が入れたものです。コマンドが見つからないときは、新しいターミナルを開き直してください。

## データの置き場所

| 場所 | 中身 | git |
|---|---|---|
| `content/` | 単語データ・文法の項目・問題（だれが使っても同じ教材） | 入る |
| `var/toeic.db` | 解答ログ・学習状態・設定・報告した問題 | 入らない |
| `var/books/` | 自分の本の語リスト | 入らない |
| `var/custom.yaml` | 自分で足す語（任意） | 入らない |
| `var/gen/` | 教材の生成中の作業ファイル（消してよい） | 入らない |
| `var/server.log` | PC の起動時に裏で起動したときのログ（消してよい） | 入らない |
| `.python/` | start.bat が入れる Python（python.org 版。消すと次の起動で入れ直す） | 入らない |

- 別の場所に置きたいときは、環境変数 `TOEIC_VAR` で指定します。
- 学習状態は解答ログから作り直せます: `uv run toeic rebuild`

## 開発

```bash
uv sync                  # 開発用のツール（pytest・ruff）も入れる
uv run toeic serve       # http://127.0.0.1:8000
uv run pytest -q
uv run ruff check src tests
uv run toeic validate    # 教材を変えたら実行
```

単語データ（`content/lexicon/{tsl,ngsl,nawl,ai}.jsonl`）は `uv run toeic import-open-data` で公開データと自作の語リスト（`content/lexicon/sources/*.tsv`）から作り直せます。設計は [design.md](design.md)、データの出典とライセンスは [data-sources.md](data-sources.md) にあります。
