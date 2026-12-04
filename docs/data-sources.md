# データソース調査（2026-11-29）

## 1. 定番の参考書

### 語彙

| 書名 | 著者・出版社 | 刊行 | 特徴 |
|---|---|---|---|
| TOEIC L&R TEST 出る単特急 **金のフレーズ** | TEX加藤 / 朝日新聞出版 | 2017-01 | 1,000 語、600〜990 点レベル。短いフレーズで覚える定番書。各種ランキングで最上位の常連 |
| TOEIC L&R TEST 出る単特急 **銀のフレーズ** | TEX加藤 / 朝日新聞出版 | 2018-02 | 金フレの基礎編。600 点目標 |
| TOEIC L&R TEST 出る単特急 **金のセンテンス** | TEX加藤 / 朝日新聞出版 | 2019-02 | 文単位で覚える |
| キクタン TOEIC L&R テスト SCORE 800 | アルク | — | 音声中心。600 点から 800 点へ |

### 文法

| 書名 | 著者・出版社 | 刊行 | 特徴 |
|---|---|---|---|
| TOEIC L&R テスト **文法問題 でる1000問** | TEX加藤 / アスク出版 | 2017 | 通称「でる千」。656 ページ。Part 5 の文法問題を大量に演習する定番書 |
| TOEIC L&R TEST **文法特急**（増補改訂版） | 花田徹也 / 朝日新聞出版 | — | 1 駅 1 題形式。改訂版で Part 6 の新形式と Part 5 の問題を追加 |
| 出る問特急 **金の文法** | TEX加藤 / 朝日新聞出版 | — | 出る問特急シリーズの文法編 |
| TOEIC L&R テスト 英文法 ゼロからスコアが稼げるドリル（はじめの400問） | TEX加藤 / アスク出版 | — | 初心者向け（200〜500 点） |
| 公式 TOEIC Listening & Reading 問題集 | ETS / IIBC | 毎年 | 本番と同じ制作元。難易度の基準になる |

## 2. 書籍の内容はネット上にあるか

| 書籍 | 公式のデジタル版 | 非公式のもの | 結論 |
|---|---|---|---|
| 金のフレーズ | 物書堂「金のフレーズ 2」アプリ（1,000 フレーズ・音声付き。今後は更新せず「英単語 by 物書堂」に移行し、いずれ App Store から削除予定）。abceed の有料プランにも収録 | Brainscape にユーザー作成のカード（43 枚、見出し語のみ、非公式）。公式の全単語リストは見つからない | 合法的に一括取得できるデータはない |
| でる1000問 | 書籍の音声ダウンロード。Monoxer が出版社からライセンスを受けて組織向けに提供 | 確認できず | 同上 |
| 文法特急 | abceed に収録 | 確認できず | 同上 |
| 公式問題集 | abceed に収録（有料） | — | 同上 |

### 方針

- 自分で買った本の見出し語・番号・意味を自分で入力したものは `var/books/<id>/` に置く（私的使用の範囲）。`var/` は git 管理外なので、リポジトリを共有しても本の語リストは含まれない。
- 書籍の例文・問題文・解説の全文は、`var/` にも入れない（アプリで解きたい問題はサブエージェントにオリジナルを作らせる）。
- 違法にアップロードされたものだと知りながらダウンロードすることは、2021 年 1 月 1 日の著作権法改正で、書籍を含む全著作物について違法になった。非公式に出回っているリストは使わない。
- 自分で買った本は、見出し語と本の番号を自分で入力して `var/books/<id>/words.tsv` に置く形で使う（`toeic book init` でひな形、`toeic book fill` で空欄の意味を英和辞書から補完）。本の番号順に出題される。例文はサブエージェントが新しく作る。
- 本の中身をアプリで解きたい場合は、abceed や物書堂の公式アプリを使う。

## 3. リポジトリに入れられるオープンデータ

| データ | 内容 | ライセンス | 用途 |
|---|---|---|---|
| **TSL 1.2**（TOEIC Service List） | 1,250 語。TOEIC 対策教材 150 万語のコーパスから作成。NGSL と合わせると最近の TOEIC の 98.5% をカバー。CSV / TXT / XLSX（易しい英語の定義つき） | CC BY-SA 4.0 | TOEIC 頻出語のメインの語彙リスト |
| **NGSL** | 2,809 語の基礎語 | CC BY-SA 4.0 | TSL の前提になる基礎語彙 |
| **NAWL 1.2**（New Academic Word List） | 963 語の学術語。学術コーパス 2,880 万語から作成。英語の定義・日本語訳つき | CC BY-SA 4.0 | 論文を読む人向けの語彙（デッキ `nawl`） |
| **EJDict-hand** | 英和辞書。TXT / SQLite。2025 年に LLM による大規模な校正済み | CC0（パブリックドメイン） | 日本語訳の付与、誤答選択肢の類義語チェック |
| 自作・サブエージェント生成の問題 | 例文、Part 5 問題 | 自分で決められる | 問題バンク本体 |

> 自作の語リスト `content/lexicon/sources/ai.tsv`（AI 研究・ソフトウェア開発の語。TSL・NGSL・NAWL に無い語）はこのリポジトリで作ったもの。

> TSL・NGSL・NAWL は ShareAlike（継承）なので、これらを加工した `content/lexicon/` を配布する場合は CC BY-SA 4.0 になる。出典は `content/lexicon/LICENSE.md` に明記した。

## 4. 無料で解ける公式・準公式の問題（リンクで参照、コピーはしない）

- IIBC 公式サンプル問題（Part 5）：https://www.iibc-global.org/toeic/test/lr/about/format/sample05.html
- ETS TOEIC L&R Sample Test（PDF）：https://www.mx.ets.org/content/dam/ets-org/pdfs/toeic/toeic-listening-reading-sample-test.pdf
- アルク「Part 5 形式の練習問題 54 問」（非公式・解説付き）：https://ej.alc.co.jp/entry/20201109-toeic-daily-part5

LLM 生成問題の難易度が本番に合っているかを確かめる基準として使う。

## 出典

- 単語帳ランキング：https://resemom.jp/mitsukaru-eikaiwa/toeic-vocabulary-book/ ・ https://toraiz.jp/english-times/book/2806 ・ https://englishhub.jp/news/toeic-vocabulary.html
- 文法書ランキング：https://www.agaroot.jp/english/column/toeic-recommended-grammar-books/ ・ https://my-best.com/4011
- 銀のフレーズ：https://www.kinokuniya.co.jp/f/dsg-01-9784023316843
- 出る問特急 金の文法：https://www.ehonnavi.net/ehon00.asp?no=204779
- でる1000問（CiNii）：https://ci.nii.ac.jp/ncid/BB18945601
- Monoxer × でる1000問：https://ascii.jp/elem/000/004/111/4111730/
- 文法特急 増補改訂版：https://booklive.jp/focus/author/a_id/6656
- 物書堂「金のフレーズ 2」：https://apps.apple.com/jp/app/id1216020754
- abceed：https://apps.apple.com/jp/app/id1060016132
- Brainscape（非公式）：https://api.brainscape.com/packs/toeic-test-1576017
- TSL：https://www.newgeneralservicelist.com/toeic-service-list
- NAWL：https://www.newgeneralservicelist.com/new-academic-word-list
- EJDict：https://github.com/kujirahand/EJDict
- py-fsrs：https://open-spaced-repetition.github.io/py-fsrs/fsrs.html
- 文化庁「侵害コンテンツのダウンロード違法化」：https://www.bunka.go.jp/seisaku/chosakuken/hokaisei/92735201.html
