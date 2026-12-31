# 使い方

導入と起動は [README](../README.md) を見てください。

## できること

- **単語**: TSL（TOEIC Service List）・NGSL の約 4,000 語、論文に多い学術語（NAWL 約 950 語）、AI 研究・ソフトウェア開発の語（約 760 語）、または自分の本の語リストを、FSRS による間隔反復で出題します。1 日の上限はありません。新しい語は意味を見せずに出題し、知っている語はすぐ先へ、知らない語は答え合わせで覚えてもう一度確かめます。意味がわかる → 英語が出てくる → 文の中で使える、の 3 段階を、4 択・○×・文字の並べ替え・スペル入力・聞き取り・例文の穴埋め・派生語など 12 の形式で、定着に合わせて出し分けます。数をこなしたいときは、「設定」の「単語の出題形式」で、選択式だけにするなど、使う形式を選べます。正解したら自動で次の問題へ進みます（「設定」で切り替え）。
- **文法**: Part 5 の判断ルールを 36 項目に分け、前提関係と習熟度の推定から「今やるべき項目」の問題を、正答率 7 割前後になる難しさで出題します（「設定」の「文法の難しさ」で 8 割・6 割にも変えられます）。診断テストと、習熟した項目の復習にも対応しています。
- **リスニング**: 易しい順に「短い文の意味」→「書き取り」→「応答問題（Part 2）」→「会話（Part 3）」→「説明文（Part 4）」の 5 種類を、16 の技能（数字の聞き取り、遠回しな応答、話し手の意図など）ごとの実力の推定に合わせて出題します。話し手は米・英・加・豪の 4 か国。再生の速さ（0.8〜1.2 倍）、聞き直しの可否（本番と同じ 1 回だけにもできる）、出題する種類（書き取りを外すなど）・訛りを「設定」で選べます。答えたあとにスクリプト・和訳・設問ごとの解説が出ます。音声は AI（Gemini TTS）で作ったもので、初めて使うときに画面の「音声をダウンロード」で取り込みます（GitHub Releases から。数十 MB）。
- **長文と言い回しを聞く**: リスニングの画面の「長文を聞く」では、連続ドラマ・短い話・ラジオを、英文を隠したまま通して聞けます。1 文ずつ戻る・その文だけくり返す・英文と訳を出すこともできます。好きな英文を貼り付けて、ブラウザの音声で聞くこともできます（英文は自分の PC の中にだけ保存します）。「言い回し」では、TOEIC によく出る表現を場面別に、例文つきでくり返し流します。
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
| `/generate-listening` | リスニングの問題を作り、音声を作って音声パックにする（音声には Gemini の API キーが必要） |
| `/fix-flagged` | 解答画面で報告した問題を直す |

作った教材は `content/` に追加され、起動中のアプリがそのまま読み込みます。コミットして共有すれば、他の人も同じ問題を使えます（学習の記録や設定は含まれません）。

### リスニングの音声を作る（教材を作る人だけ）

学習者は音声パックをダウンロードするだけで、API キーは要りません。問題を足した人が音声を作って配ります。

```bash
export GEMINI_API_KEY=...                         # Google AI Studio の API キー（ファイルに書くなら git 管理外の場所に）
uv run toeic listening audio --dry-run            # 作る音声の数
uv run toeic listening audio                      # 1 つずつすぐ作る（var/audio/ と content/listening/audio.jsonl）
uv run toeic listening batch-submit               # または Batch API にまとめて投入（半額。1 日のリクエスト数の上限にかからない）
uv run toeic listening batch-collect              # 終わったバッチの音声を受け取る（終わるまで時間をおいて繰り返す）
uv run --with faster-whisper toeic listening asr --redo   # 音声認識で読み違いを探し、あれば消す（もう一度 audio で作り直す）
uv run toeic listening pack audio-20261204        # 新しい音声を zip にまとめる
gh release create audio-20261204 var/gen/packs/audio-20261204.zip --title audio-20261204 --notes 'リスニングの音声'
```

声・話し方の指示・モデルは `content/listening/voices.yaml` で決めます（変えると音声を作り直します）。音声のファイルはリポジトリに入れず、`content/listening/audio.jsonl`（ハッシュの一覧）と `packs.json`（音声パックの URL）だけをコミットします。ダウンロードした音声は、ハッシュが一覧と一致するものだけを使います。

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
