# TOEIC Trainer

TOEIC L&R の単語と文法（Part 5）を、解いた結果に合わせて出題する学習 Web アプリです。自分の PC で動かし、学習の記録はその PC の中にだけ保存されます。

Python などを先に入れておく必要はありません（初回だけインターネット接続が必要です）。

- [Windows](#windows)
- [Linux / macOS](#linux--macos)

## Windows

### 1. ZIP をダウンロードする

**[ZIP をダウンロード（TOEIC-main.zip）](https://github.com/Motoki0705/TOEIC/archive/refs/heads/main.zip)** を押します。

このページの上にある緑の **Code** ①から **Download ZIP** ②を押しても同じです。

![Code ボタンを押し、Download ZIP を押す](docs/images/01-download.png)

### 2. ZIP を展開する

ダウンロードした **TOEIC-main** を選び①、**すべて展開**②、**展開**③の順に押します。

![TOEIC-main.zip を選び、すべて展開、展開の順に押す](docs/images/02-extract.png)

展開したフォルダーに学習の記録も保存されます。あとで消さない場所に展開してください（「参照」で変えられます）。

### 3. start をダブルクリックする

展開が終わると開くフォルダーの中の **TOEIC-main** を開き、**start**（種類が「Windows バッチ ファイル」のもの）をダブルクリックします。

![TOEIC-main フォルダーの中の start をダブルクリック](docs/images/03-start.png)

### 4. 確認の画面が出たら「実行」を押す

インターネットから入手したファイルなので、確認の画面が出ます。**実行** を押します。

![セキュリティの警告で「実行」を押す](docs/images/04-warning.png)

- 「Windows によって PC が保護されました」と出たときは、**詳細情報** → **実行** を押します。
- 毎回出ないようにするには、start を右クリック →「プロパティ」→ 下の「許可する」にチェックを入れて「OK」を押します。

### 5. 準備が終わるまで待つ

黒い画面で準備が進みます。初回は uv（Python の管理ツール）、Python、ライブラリを入れるので、数分かかります。

![初回の準備が進んでいる黒い画面](docs/images/05-console.png)

準備が終わると、ブラウザでアプリ（`http://127.0.0.1:8000`）が開きます。**診断テストから始める** か **単語を始める** を押して始めてください。

![アプリのホーム画面](docs/images/06-app.png)

- 黒い画面がアプリの本体です。使っている間は閉じないでください。閉じると終了します。
- 次回からは start をダブルクリックするだけで、数秒で開きます。

## Linux / macOS

ターミナルで次の 1 行を実行します（ダウンロード・展開・起動まで行います）。

```sh
curl -L https://github.com/Motoki0705/TOEIC/archive/refs/heads/main.tar.gz | tar xz && cd TOEIC-main && sh start.sh
```

初回は uv・Python・ライブラリを入れるので数分かかり、終わるとブラウザでアプリが開きます。次回からは `TOEIC-main` フォルダーで `sh start.sh` を実行します。終了するときは Ctrl+C を押します。

## オプション

起動するときに後ろに付けます（例: `sh start.sh --port 8001`、Windows は `start.bat --port 8001`）。

| オプション | 内容 |
|---|---|
| `--port 8001` | ポートを変える（8000 がほかのアプリで使われているとき） |
| `--host 0.0.0.0` | スマホなど、同じネットワークの端末から開けるようにする。認証はないので、自宅の LAN や Tailscale の中だけで使う |
| `--no-open` | ブラウザを開かない |

## データ・更新・アンインストール

- **データ**: 学習の記録・設定・自分の本の語リストは、フォルダーの中の `var` にだけ保存されます。バックアップは `var` をコピーするだけです。
- **更新**: 新しい ZIP を展開し、古いフォルダーの `var` を新しいフォルダーにコピーします（git で入手した場合は `git pull`）。
- **アンインストール**: フォルダーを削除します。uv も消す場合は [uv の手順](https://docs.astral.sh/uv/getting-started/installation/#uninstallation) に従ってください。

---

使い方（自分の本の単語・教材の増やし方・開発）は [docs/usage.md](docs/usage.md) にあります。単語データは TSL / NGSL（CC BY-SA 4.0）と EJDict-hand（CC0）にもとづきます（[出典](content/lexicon/LICENSE.md)）。本プロジェクトは ETS および IIBC とは関係ありません。TOEIC は ETS の登録商標です。
