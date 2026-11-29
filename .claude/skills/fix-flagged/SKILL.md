---
name: fix-flagged
description: Web アプリで「この問題を報告」された問題を確認し、直す・取り下げる・問題なしにするのいずれかで処理する。「報告された問題を直して」「/fix-flagged」で使う。
---

# 報告された問題の処理

```bash
uv run toeic items flagged
```

各問題について、報告のメモ（`notes`）と問題本体（`item`）を読み、必要なら `toeic-item-verifier` に正解を伏せて解かせて（stem と choices だけを渡す）判断する。

| 判断 | 操作 |
|---|---|
| 問題なし（報告が誤解） | `uv run toeic items set-status <id> approved`（報告は解決済みになる） |
| 解説・訳・distractor_kcs だけ直す | 該当ファイルの該当行を Edit で直してから `set-status <id> approved`。**stem は変えない**（問題 id は stem から決まるため） |
| 問題文や選択肢が誤り | `set-status <id> retired` で取り下げ、直した問題を generate-items の手順 3〜5（check → blind → 検証 → reconcile）で新しく追加する |

`choices` や `answer` を変えた場合も、過去の解答ログと食い違うので取り下げ＋新規追加にする。

最後に `uv run toeic validate` を実行し、処理内容を一覧で報告する。**コミットはユーザーに頼まれたときだけ。**
