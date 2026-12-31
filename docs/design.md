# TOEIC 学習リポジトリ 設計書（v0.3 / 2026-11-29）

v0.1 からの変更点:

- リポジトリには **誰が使っても同じもの（コード・教材・単語データ）だけ** を入れ、clone すればだれでも使えるようにした。解答ログ・設定・自分の本の語リスト・自分で足す語は `var/`（git 管理外）に置く。
- UI は最初から **Web**（FastAPI、スマホ対応）。CLI は教材パイプラインと管理用。
- 問題の生成と単語の補強は **Claude API ではなく Claude Code のサブエージェント** で行う。API キーは不要。

## 0. ゴールと方針

- 学習の軸は **語彙** と **文法（Part 5 形式）** の 2 つ。
- 問題は増やし続ける。単語の 4 択・スペル入力はテンプレートでその場で作る。例文の穴埋めと文法問題はサブエージェントが作る。
- 解答はすべて **追記専用のログ**（`attempts`）に貯める。学習状態はログから計算し直せる派生データとして扱う。アルゴリズムを変えても過去の記録を捨てずに済む。
- 次に何を解くかは学習エンジンが決める。
  - 語彙は忘却曲線にもとづく間隔反復（FSRS）。
  - 文法は KC（判断ルール）の前提関係グラフと習熟度の推定にもとづく。

### 技術スタック

| 用途 | 採用 | 理由 |
|---|---|---|
| 言語 | Python 3.12+ / uv | データ処理が楽。依存関係を固定できる |
| スキーマ | Pydantic v2 | 教材・問題・サブエージェントの出力を 1 か所で検証できる |
| 教材 | YAML（手書き）/ JSONL（生成物）/ TSV（書籍の語リスト） | git で差分を見やすい |
| 学習ログ | SQLite（WAL） | ローカル完結。`var/toeic.db` 1 つでバックアップできる |
| 間隔反復 | `fsrs`（py-fsrs 6, FSRS-6） | Anki でも採用されている現行標準 |
| Web | FastAPI + Jinja2 + 素の JS/CSS | ビルド不要。スマホのブラウザで動く |
| 生成 | Claude Code のサブエージェント + スキル | API キー不要。作成役と検証役を分けられる |

---

## 1. 全体アーキテクチャ

```
┌─────────────── Content（git 管理） ────────────────┐
│ lexicon  : TSL / NGSL + 英和辞書 + 補強データ        │
│ grammar  : KC グラフ（36 項目、前提関係の DAG）       │
│ items    : 問題バンク（JSONL、1 行 1 問）             │
└────────▲──────────────────────────┬────────────────┘
         │ reconcile（合格した問題だけ）  │ 読み込み（変更を自動検知）
┌────────┴───────────────┐   ┌────────▼──────────────────┐
│ 生成（Claude Code）       │   │ Web アプリ（FastAPI）        │
│ gen-plan → writer        │   │ 出題エンジン                 │
│ → check → blind          │◀──│  ・FSRS（語彙カード）         │
│ → verifier → reconcile   │計画│  ・Elo（文法 KC の習熟度）     │
└──────────────────────────┘   └────────▲──────────────────┘
                                        │ 派生（rebuild で再計算）
                              ┌─────────┴──────────────────┐
                              │ attempts（追記専用, SQLite）   │
                              └────────────────────────────┘
```

| 概念 | 意味 | 例 |
|---|---|---|
| 学習対象 | 覚えたい・身につけたいもの | 語彙カード `w.invoice.1 × 認識`、文法 KC `g.rel.whose` |
| 問題（Item） | 学習対象を測る 1 問 | 「The hotel can ------- up to 200 guests.」 |
| 解答（Attempt） | 1 回解いた記録 | 08:12、選択肢 B、4.2 秒、正解 |

1 つの学習対象に問題を何問も用意し、毎回違う問題で測る。問題文そのものを覚えてしまうのを避けるため。問題を増やし続ける理由もここにある。

---

## 2. ディレクトリ構成

```
TOEIC/
├── CLAUDE.md                     # Claude Code 向けの作業ルール
├── .claude/
│   ├── agents/                   # サブエージェント
│   │   ├── toeic-item-writer.md      # 問題の作成役
│   │   ├── toeic-item-verifier.md    # 正解を伏せて解く検証役（Read のみ）
│   │   ├── toeic-listening-writer.md # リスニングの台本と設問の作成役
│   │   ├── toeic-listening-verifier.md # リスニングの検証役（Read のみ）
│   │   └── toeic-lexicon-enricher.md # 単語の補強役
│   └── skills/                   # オーケストレーション手順
│       ├── generate-items/       # /generate-items [cloze|<kc>|<n>]
│       ├── generate-listening/   # /generate-listening
│       ├── enrich-lexicon/       # /enrich-lexicon [n]
│       └── fix-flagged/          # /fix-flagged
├── content/
│   ├── lexicon/{tsl,ngsl,nawl,ai}.jsonl  # 公開データと sources/*.tsv から生成（toeic import-open-data）
│   ├── lexicon/enrich/*.jsonl    # サブエージェントによる補強（後のファイルが優先）
│   ├── grammar/kc_graph.yaml
│   ├── items/{grammar,vocab}/*.jsonl
│   └── listening/                # skills.yaml（技能の KC）、voices.yaml（声）、sets/*.jsonl（台本と設問）、
│                                 # passages/*.jsonl（長文）、phrases.jsonl（言い回し）、
│                                 # audio.jsonl（音声のハッシュの一覧）、packs.json（音声パックの URL）
├── data/raw/                     # 公開データのダウンロード先（git 管理外）
├── var/                          # 自分だけのデータ（git 管理外。TOEIC_VAR で場所を変えられる）
│   ├── toeic.db                  # 解答ログ・学習状態・設定・報告した問題・聞いた記録・自分の英文
│   ├── books/<id>/{book.yaml,words.tsv}  # 自分の本の語リスト
│   ├── custom.yaml               # 自分で足す語（任意）
│   ├── enrich/*.jsonl            # 自分の本・自分で足した語だけの補強
│   ├── audio/<key>.mp3           # リスニングの音声（音声パックからダウンロード、または toeic listening audio で作る）
│   └── gen/<batch>/              # 生成の作業ディレクトリ（下書き・検証結果・不合格）
├── src/toeic/
│   ├── config.py  models.py  store.py  pipeline.py  cli.py  audio.py  tts.py
│   ├── content/{loader,validate,opendata}.py
│   ├── engine/{srs,mastery,vocab,grammar,listening,listen,apply,common}.py
│   └── web/{app,views}.py, templates/, static/
└── tests/
```

---

## 3. データモデル

### 3.1 語彙（`content/lexicon/*.jsonl`）

```json
{"id": "w.invoice", "lemma": "invoice", "pos": "noun",
 "senses": [{"id": "w.invoice.1", "ja": "請求書", "en": "...", "example": "...", "example_ja": "..."}],
 "forms": ["invoices"], "family": [{"lemma": "invoice", "pos": "verb"}],
 "collocations": ["issue an invoice"], "decks": {"tsl": 412, "ngsl": 2650}, "ref_ja": "（EJDict の原文）"}
```

- 読み込み順: `ngsl` → `tsl`（同じ語はデッキ情報を統合）→ `enrich/*.jsonl`（補強で上書き、`enriched: true`）→ `var/custom.yaml` → `var/books/*/words.tsv` → `var/enrich/*.jsonl`（自分の本にしかない語の補強）。
- 語義 id（`w.invoice.1`）は学習カードの id になるので、**一度付けたら変えない**。補強でも既存の id は残す（`toeic lexicon check` が確認する）。
- 自動生成の意味（EJDict から抽出）は誤訳や TOEIC で使わない意味を含む。学習中の語から順にサブエージェントで補強する。

### 3.2 書籍（`var/books/<id>/`、git 管理外）

`book.yaml`（`id`, `title`）と `words.tsv`（`no`, `lemma`, `ja`, `pos`, …）。自分で買った本の見出し語と番号を自分で入力する。人ごとに違うデータなので git には入れない（詳しくは `docs/books.md`）。`ja` が空なら `toeic book fill <id>` で英和辞書から補完する。デッキ `book:<id>` として本の番号順に出題する（設定の出題順の先頭に `book:*`）。

### 3.3 文法 KC グラフ（`content/grammar/kc_graph.yaml`）

KC は「1 つの判断ルール」。9 分類 36 項目（品詞・動詞の形・準動詞・代名詞・接続・関係詞・比較・数量・語法）。各 KC は `weight`（Part 5 での出題比率の見積もり）、`prerequisites`、`summary`、`tips` を持つ。語彙問題（Part 5 の約 4 割）は単語側で扱う。

### 3.4 問題（`content/items/**/*.jsonl`、1 行 1 問）

```json
{"id": "g-4d711a71ed", "type": "part5_grammar",
 "stem": "The new software has been ------- installed on all office computers.",
 "choices": ["success", "successful", "successfully", "succeed"], "answer": 2,
 "kcs": ["g.pos.adv_slot"], "distractor_kcs": {"1": "g.pos.adj_slot"},
 "explanation_ja": "...", "translation_ja": "...", "difficulty_prior": -0.3,
 "provenance": {"generator": "subagent:toeic-item-writer", "batch": "20261129-...", "created_at": "2026-11-29",
                "verified_by": "subagent:toeic-item-verifier"},
 "status": "approved"}
```

- `type`: `part5_grammar`（KC 必須）/ `vocab_cloze`（語義 id 必須、単語の「用法」の形式として出題）/ `part5_vocab`
- `id`: 種類 + 正規化した問題文のハッシュ。重複の検出にも使う。**問題文を変えると別の問題になる**（直すときは取り下げて新規追加）。
- `distractor_kcs`: 誤答を選んだ人が誤解している KC。誤答時の解説と、その KC の習熟度の補正に使う。
- `status`: `approved` だけが出題される。`retired` は取り下げ。

### 3.5 解答ログ（SQLite）

- `attempts`（追記専用）: 時刻、学習日（4 時区切り）、種類、モード、カード、問題、選択・入力、正誤、解答時間、ヒント使用、補足（選択肢の並びなど）。
- 派生データ（`toeic rebuild` で attempts から作り直せる）: `cards`（FSRS）、`kc_state`（θ、回数、直近の正誤、習熟日時）、`item_state`（問題の難易度 b、正答数、合計時間）、`card_log`（復習ごとの評価・状態・安定度。単語の段階の推移に使う）、`kc_log`（更新ごとの θ。文法の予測正答率の推移に使う）。FSRS のファジングを切っているので、作り直しても同じ結果になる（テストで確認）。
- 派生データの作り方を変えたら `store.DERIVED_VERSION` を上げる。起動時に `meta.derived_version` と比べ、ちがえば自動で作り直す。
- 単語の解答の `payload.format` に出題形式を記録する（形式ごとに採点の基準がちがうため。記録のない古い解答は認識 = 意味を選ぶ、想起 = スペル、用法 = 例文問題として扱う）。
- その他: `pending`（出題中の問題と正解。ブラウザには正解を送らない）、`item_flags`（報告）、`settings`、`meta`。

---

## 4. 教材の生成（サブエージェント）

### 4.1 役割分担

| 役割 | 誰が | 道具 |
|---|---|---|
| 計画 | `toeic gen-plan` | 学習状況と在庫から、どの KC に何問必要かを計算 |
| オーケストレーション | Claude Code のメインセッション（スキル） | バッチ作成、並列起動、結合、取り込み |
| 作成 | `toeic-item-writer` | `var/gen/<batch>/draft-*.jsonl` にだけ書き、`toeic items check` を通す |
| 検証 | `toeic-item-verifier` | **正解を伏せた問題をプロンプトで受け取って解く**。道具は Read のみ |
| 補強 | `toeic-lexicon-enricher` | 意味・品詞・例文・派生語・コロケーション |

### 4.2 問題の生成（`/generate-items`）

1. `toeic gen-plan`: KC ごとに「未出題の問題」が 12 問になるよう不足数を出す。優先度は `weight × (1 − 習熟度) × 前提の充足度`。目安の難易度は現在の θ 付近（出題時に予測正答率 0.72 の問題を選べるよう、θ の前後に散らす）。
2. KC ごとに作成役を並列起動 → `draft-<kc>.jsonl`。
3. 結合して `toeic items check`: スキーマ、未定義の KC・語義、既存問題との重複、似た問題文（Jaccard ≥ 0.75）、語数。
4. `toeic items blind`: 正解・解説・KC を除いた `{"n", "stem", "choices"}` を作り、検証役に貼って解かせる。
5. `toeic items reconcile`: **検証役の答え = 想定の正解、正解が一意、英文が自然、確信度 ≥ 3** の問題だけを `content/items/grammar/<kc>.jsonl` に追記。不合格は `var/gen/<batch>/rejected.jsonl` に理由つきで残す。
6. Web アプリは教材ファイルの変更を検知して自動で読み直す。

`/generate-items cloze` は、意味とスペルを覚えた語（`vocab_cloze` の対象）の例文穴埋めを作る。「用法」の形式の 1 つとして出題される。

### 4.3 運用中の品質管理（`/fix-flagged`）

解答後の「この問題を報告」で `item_flags` に記録され、報告された問題は出題されなくなる。`/fix-flagged` で、問題なし（approved に戻す）・解説だけ修正・取り下げ（retired、直した問題は 4.2 の手順で新規追加）を判断する。

### 4.4 単語の補強（`/enrich-lexicon`）

`toeic lexicon pending` が学習中の語 → これから出す語の順に対象を出す。補強役が 20 語ずつ書き、`toeic lexicon check`（既存の語義 id を残しているか、連番か）を通して `content/lexicon/enrich/<batch>.jsonl` に保存する。

---

## 5. 学習エンジン

### 5.1 語彙：FSRS

- **カードは 1 語義に 1 枚**。形式は 認識（意味がわかる）/ 想起（英語が出てくる）/ 用法（文の中で使える）の 3 段階に分かれ、記憶の持ち（安定度）が 4 日を超えたら想起、10 日を超えたら用法（例文か作成済みの例文問題があれば）の形式も同じカードに混ぜる（認識 2 : 想起 1 : 用法 1）。覚えたて・忘れた直後は認識だけ。以前は段階ごとに別のカードだったが、同じ語の復習が最大 3 倍になるのでやめた（古いログの `<語義 id>|recall` なども同じ 1 枚に反映する）。
- **新しい語は、意味を見せずにいきなり出題する**（mode `new`。「意味を選ぶ」を優先）。
  - 正解: 知っていたとみなし、Easy（遅ければ Good）の長い間隔から始める。ただし 4 択は勘でも当たるので、次の復習は翌学習日までにして 1 回だけ確かめる。
  - 不正解・わからない: 答え合わせで意味・例文・派生語を見せ、1 分後にもう一度出す。覚える前の解答なので Again には数えず、正答率などの集計にも入れない。
- **出題形式**（`engine/formats.py`）: 同じカードでも毎回形式を変える。覚えたて（学習中・安定度 7 日未満）は易しい形式、定着してきたら手がかりの少ない形式が出やすい。同じカードで前回と同じ形式は重み 1/4、直前の問題と同じ形式は 1/2。**間違えた形式は、正解できるまで同じ形式で出す**。設定 `vocab_formats` で使う形式を選べる。
- 正解したら、正解の選択肢を一瞬（0.45 秒）見せて自動で次へ進む（設定 `vocab_auto_next`）。止まるのは間違えたときだけ。

| 段階 | 形式 | 必要なもの | 重み（覚えたて / 定着） | 速い（Easy） / 遅い（Hard） | 上限 |
|---|---|---|---|---|---|
| 認識 | 意味を選ぶ（英→日 4 択） | — | 3 / 1 | 2.5 / 8 秒 | Good |
| 認識 | ○×で答える（意味が合っているか） | — | 1.5 / 0.5 | 1.5 / 5 秒 | Good |
| 認識 | 聞いて意味を選ぶ | ブラウザの英語音声 | 1 / 2 | 3.5 / 10 秒 | Good |
| 認識 | 例文の中の意味 | 例文 | 1 / 2 | 5 / 15 秒 | Good |
| 想起 | 英語を選ぶ（日→英 4 択） | — | 3 / 0.5 | 3 / 9 秒 | Good |
| 想起 | 文字の並べ替え | — | 2 / 1 | 6 / 20 秒（※ +0.6 / +2 秒） | Easy |
| 想起 | スペルを書く | — | 1 / 3 | 4 / 15 秒（※ +0.4 / +1.5 秒） | Easy |
| 想起 | 聞いて書く | ブラウザの英語音声 | 0.5 / 2 | 6 / 20 秒（※ +0.6 / +2 秒） | Easy |
| 用法 | 例文の穴埋め（選択） | 例文 | 3 / 1 | 6 / 20 秒 | Good |
| 用法 | 例文の穴埋め（入力） | 例文 | 1 / 2.5 | 8 / 25 秒（※ +0.6 / +2 秒） | Easy |
| 用法 | 派生語を選ぶ（品詞で判断） | 例文 + 品詞のちがう派生語 2 つ以上 | 1.5 / 1.5 | 6 / 20 秒 | Good |
| 用法 | 例文問題（作成済み） | `/generate-items cloze` の問題 | 2 / 2 | 6 / 25 秒 | Good |

※ 入力する形式の秒数は 5 文字の語の基準。5 文字を超える 1 文字ごとに、速い / 遅いの基準をかっこ内の秒数ずつ延ばす（長い語は打つのに時間がかかるため）。

- 例文・派生語は `/enrich-lexicon` で付く。例文の中に見出し語（または活用形）が見つからない語義では、例文を使う形式は出さない。どの形式も作れないときは「意味を選ぶ」「スペルを書く」に戻る。
- 「聞いて〜」の形式は、ブラウザに英語の音声合成があるときだけ（`/api/vocab/next?audio=1`）。読み上げはブラウザで行うので、その語はブラウザに送られる（個人用なので許容）。
- 評価の変換: 不正解・わからない → Again、遅い正解・ヒント使用 → Hard、正解 → Good、速い正解 → Easy。選ぶ形式は勘でも当たり、速さと定着の関係も見られなかったので Good まで。Easy は入力する形式だけ。
- **短いステップ**: 覚えかけのカードは FSRS の短いステップ（1 分後・10 分後）を通ってから日単位の間隔に移る。最初の 1 問に正解した語はステップを省く。
- **1 日の上限はない**。出す順は、覚えかけの語の確認 → 期限の来た復習（古い順）。復習 2 問ごと（設定 `vocab_new_every`。覚えかけの確認は数えない）に新しい語を 1 つ混ぜ、期限の来た復習がなければ続けて新しい語を出す。新しい語も尽きたら、覚えかけのカードを 20 分先まで前倒しで出す。
- 誤答の選択肢: 同じ品詞の語から、過去に取り違えた語（2 つまで）→ つづりの似た語（adopt に対する adapt など）→ 頻度帯の近い語の順に選ぶ。つづりの似た語は、安定度 4 日未満は 0、21 日未満は 1、それ以上は 2 つ。「英語を選ぶ」は易しいので常に 2 つ。意味の近い語は除く（訳の重なり、訳が相手の英和辞書の原文に出てくるか、出だしのつづりが同じ語は訳の漢字の重なりで判定）。○× で違う意味に ○ と答えた場合も、取り違えとして記録する。
- 段階の表示: 学習中（FSRS の Learning / Relearning）、短期（安定度 7 日未満）、中期（7〜21 日）、定着（21 日以上）。
- 目標記憶率は既定 0.90（設定で変更）。

### 5.2 文法：Elo による KC 習熟度

```
P(正解) = σ(θ_kc − b_item)
θ_kc   ← θ_kc   + K_user(n) · (y − P)      K_user = 1.2 / (1 + 0.08n)
b_item ← b_item − K_item(n) · (y − P)      K_item = 0.6 / (1 + 0.05n)
y = 1（20 秒以内の正解）… 0.6（遅い正解）, 0（不正解）
```

- 誤答の選択肢に `distractor_kcs` があれば、その KC の θ も少し下げる。
- **習熟**: p = σ(θ) ≥ 0.85、6 問以上、直近 6 問の誤りが 1 問以下。習熟した KC には FSRS の復習カードを作り、期限が来たら確認問題を出す。
- 診断テストでは更新幅を 1.5 倍にして早く推定する。

### 5.3 出題の順序

1. 期限の来た KC 復習カード。
2. 重点 KC（7 割）: 優先度 `weight × (1 − p) × 前提の充足度` の上位 3 つから重み付きで選ぶ。前提 KC の p が 0.70 未満だと充足度が下がる。
3. 交互練習（3 割）: 着手済みの KC から、苦手なほど選ばれやすく。
4. 問題の選択: 予測正答率が 0.72 に近く、最近解いていない問題。報告された問題は除外。
5. 診断テスト: 未着手の KC を分類順に 1 問ずつ。


---

### 5.4 リスニング

- **形式（易しい順）**: `lc_short`（1 文を聞いて日本語の意味を 4 択）→ `lc_dictation`（1 文の一部を書き取る）→ `part2`（質問に続く応答 (A)(B)(C) を音声だけで聞いて選ぶ）→ `part3`（2〜3 人の会話と設問 3 つ）→ `part4`（1 人の説明文と設問 3 つ）。Part 1 は画像が要るので扱わない。
- **技能**: `content/listening/skills.yaml` の 16 個（l.short.* / l.p2.* / l.p3.* / l.p4.*）。前提関係で 短い文 → Part 2 → Part 3 → Part 4 と進む。設問ごとに 1 つの技能を持つ。
- **推定と出題**: 文法と同じ Elo（5.2）と出題の順序（5.3）。解答ログは設問ごとに 1 行（`item_id` は `l-xxxxxxxxxx#n`）。観測値は 1 回で聞き取れた正解 = 1、2 回 = 0.85、3 回以上 = 0.7、0.95 倍より遅い再生では 0.85 倍。答える前にスクリプトを見た解答は記録するが推定には使わない。音声がそろっていない問題と、設定で外した種類・訛りの問題は出さない。外した種類でしか問わない技能（書き取りだけの `l.short.words` など）は、習熟の一覧と平均にも入れない。
- **難しさの幅**: 形式、`difficulty_prior`（-2〜2）、訛り（米・加は易しめ、英・豪は難しめ）、言い換えの大きさ、3 人の会話。学習者の側では、狙う正答率（設定）・再生の速さ・聞き直しの可否。
- **書き取りの採点**: 大文字小文字・記号・空白を無視（8:45 = 8.45）、`accept` の別の書き方（eight forty-five）も正解。6 文字以上の語句は 1 文字の誤りまで正解（「つづりに小さな誤り」と表示）。

### 5.5 リスニングの音声

- **作り方**: 発話ごとに 1 つの音声（クリップ）を Gemini TTS（`voices.yaml` の `model`。既定は Flash-Lite）で作り（Batch API でまとめて投入するか、1 つずつ。どちらも同じ key・同じ音声の形になる）、ffmpeg で前後の無音を削って MP3（モノラル 48 kbps）にする。数字・記号は台本の `say`（読み上げ用）に語で書いておく（読み違いで正解が変わらないように）。
- **声**: 訛り × 性別ごとに声の候補を決め、同じ問題に同じ訛り・性別の話し手が 2 人いれば別の声にする。訛りは話し方の指示（style）で付ける。
- **key**: `sha1(モデル, 声, 指示, 読み上げる英文)` の先頭 16 桁。台本や声の設定を変えると key が変わり、作り直しになる。
- **確認**: `toeic listening asr` が faster-whisper（CPU）で聞き取り、台本（`say` か `text` の近いほう）との一致度が 0.85 未満のクリップを読み違いとして報告する（`--redo` で消して作り直す）。
- **配布**: 音声はリポジトリに入れない。`toeic listening pack` で zip（無圧縮）にまとめて GitHub Releases に置き、`packs.json` に URL・sha256・バイト数を記録する。学習者の画面（または `toeic listening fetch`）は、パックの sha256 と、中のファイルごとの sha256（`audio.jsonl`）が一致するものだけを `var/audio/<key>.mp3` に置く（パックの中のパスは使わない）。
- **再生**: ブラウザが発話を順に再生する（話し手が替わるとき 0.5 秒、Part 2 の質問と応答の間 1.3 秒、応答の間 1 秒の間を入れる）。

### 5.6 聞く教材（長文・言い回し）

問題を解かずに、通して聞く・くり返し聞くための教材。採点も実力の推定もしない（`engine/listen.py`）。

- **長文**（`Passage`）: 連続ドラマ・短い話（`story`）とラジオ（`talk`）。1 行 = 1〜2 文が、音声・和訳・くり返しの単位。最初は英文も訳も隠して聞く。連続ものは `series`・`episode` でつながり、同じ登場人物はどの話でも同じ声になる（声はシリーズ名と登場人物の名前から決める）。1 つの話の中で、訛りと性別の両方が同じ話し手は置かない（声で聞き分けるため）。
- **言い回し**（`Phrase`）: よく出る表現を 10 の場面に分け、「言い回し → 例文 1 → 例文 2」を決めた回数ずつ、止めるまで順に流す。例文ごとに訛りと性別が変わる。「まねして言う間をあける」では、いま聞いた音声と同じくらいの長さだけ待つ。始める位置は、聞いた回数がいちばん少ない言い回し。
- **自分の英文**: 貼り付けた英文を文ごとに分け（`split_sentences`）、ブラウザの音声合成で読む。`var/toeic.db` の `my_texts` にだけ保存する。
- **記録**: 最後まで聞いたら（長文は 8 割以上の行を聞いたとき）`plays` に 1 行足す。学習状態には使わないので `rebuild` の対象ではない。
- **音声**: 問題と同じ仕組み（5.5）。話し方の指示は `voices.yaml` の `styles.story` / `styles.talk`。音声が手元に無い行は、ブラウザの音声合成で読む。

## 6. Web 画面

| パス | 内容 |
|---|---|
| `/` | 今日の復習数、覚えた語、正答率、文法の習熟、重点 KC、7 日の復習予定 |
| `/study/vocab` | 単語の出題（12 の形式。キー操作 1〜4 / O・X / 0 / Enter、並べ替えは文字キーと Backspace） |
| `/study/grammar` | Part 5 の出題（`?mode=diagnostic` で診断テスト） |
| `/progress` | 学習状況（旧「文法マップ」と「単語帳」を統合）。横長の一画面に、概要の数値、30 日の推移（単語の段階の面グラフ・Part 5 予測正答率・解答数）、段階の分布と苦手な語、形式ごとの正答率（横棒）、分野ごとの文法の状態（積み上げ棒）。単語一覧（検索・絞り込み）と項目ごとの習熟度は詳細パネルに出し、`#words`・`#grammar` 付きの URL で直接開ける |
| `/kcs/<id>` | 文法項目の詳細（習熟度の推移・前提関係・最近解いた問題） |
| `/words/<語義 id>` | 単語の詳細（意味・例文・記憶率と次の復習・使える形式・解答の履歴） |
| `/generate` | 教材の現状（項目ごとの問題数と不足、単語の補強状況、形式ごとに使える語の数、報告された問題）、次にやること、スキルの実行のしかた |
| `/study/listening` | リスニングの出題（発話ごとの音声を順に再生。キー操作 R 再生 / 1〜4 / 0 / Enter） |
| `/listen`、`/listen/<id>` | 長文の一覧と再生（自分の英文の追加も。キー操作 Space / ← → / L くり返す / E 英文 / J 訳） |
| `/listen/phrases` | 言い回しのくり返し再生（場面・回数・まねする間） |
| `/settings` | 目標記憶率、セッションの問題数、単語（デッキの順番・新しい語の割合・自動で次へ・出題形式）、リスニング（種類・難しさ・速さ・聞き直し・訛り） |

旧 `/kcs` と `/words` は `/progress` にリダイレクトする。

API: `GET /api/{vocab,grammar,listening}/next`, `POST /api/{vocab,grammar,listening}/answer`, `POST /api/listening/script`（答える前にスクリプトを見る）, `POST /api/listen/played`（最後まで聞いた）, `GET|POST /api/listening/fetch`（音声パックのダウンロード）, `GET /audio/<key>.mp3`, `POST /api/items/<id>/flag`。正解は `pending` テーブルに置き、ブラウザにはトークンだけを渡す。既定では `127.0.0.1` で待ち受ける（スマホから使うときは `--host 0.0.0.0` を同じ LAN か Tailscale 内で）。

## 7. CLI

```
toeic serve [--host 0.0.0.0]         # Web アプリ
toeic import-open-data               # TSL / NGSL / EJDict → content/lexicon/
toeic book init <id> --title ...     # 書籍の語リストのひな形
toeic book fill <id>                 # 空欄の意味・品詞を英和辞書で補完
toeic validate                       # 教材の整合性（CI でも実行）
toeic gen-plan                       # 生成計画（JSON）
toeic batch-id <slug>                # var/gen/<batch>/ を作る
toeic items check|blind|reconcile|flagged|set-status
toeic lexicon pending|check|apply
toeic listening plan|check|blind|reconcile|set-status   # リスニングの問題
toeic listening add                  # 聞く教材（長文・言い回し）を追加
toeic listening audio|batch-submit|batch-collect|asr|pack|fetch   # 音声の生成・読み違いの確認・音声パック
toeic rebuild                        # attempts から学習状態を作り直す
toeic stats
```

## 8. 品質保証

- `toeic validate`: スキーマ、id の一意性、参照先の KC・語義の存在、KC グラフの循環、問題 id と問題文の一致。
- pytest: Rating の変換、Elo、診断、習熟、ログからの再計算の一致、生成パイプライン（check / blind / reconcile / 補強）、Web の画面と API。

## 9. ロードマップ

| Phase | 内容 | 状態 |
|---|---|---|
| 0 | 雛形、スキーマ、公開データの取り込み | 済 |
| 1 | 語彙（FSRS）・文法（Elo）・Web・生成パイプライン（サブエージェント） | 済（MVP） |
| 2 | 問題の充実（全 KC × 12 問、cloze）、Part 5 の時間制限ミニテスト、FSRS のパラメータ最適化（復習 1,000 回以降） | |
| 3 | リスニング（5 種類・16 技能、Gemini TTS の音声、音声パック） | 済 |
| 4 | Part 6（長文穴埋め）、言い換え問題、Part 1（写真描写。画像が必要） | |
