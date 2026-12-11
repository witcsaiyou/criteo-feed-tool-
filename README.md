# Criteo フィード 画像変換ツール

dfplus.io が作っている Criteo 用フィード（CSV）を受け取り、
**bigimage 列の webp 画像だけを JPEG に変えた** フィードを作ります。
Criteo は webp を受け付けない（PNG・JPEG・GIF のみ）ためです。

---

## しくみ

```
 dfplus.io（今のまま）
   │  Criteo 用CSVを出力
   ▼
 GitHub（6時間ごとに自動）
   │  ① CSV をダウンロード
   │  ② bigimage の webp を JPEG に変換（変換済みの画像は再利用）
   │  ③ bigimage の URL だけ書きかえる
   ▼
 GitHub Pages
   │  feed.csv と images/*.jpg を公開
   ▼
 Criteo が feed.csv を取りに来る
```

- **変えるのは bigimage 列だけ**です。id・name・producturl・description・extra_atp などの列、行の順番、クォートの付け方、文字コードは元の CSV と1文字も変わりません。
- 求人の追加・修正・削除は、これまでどおり dfplus.io（とサイト）で行います。このツールは何も判断しません。
- もともと JPEG の画像（no_image.jpg など）は、そのまま使います。

## 安全装置

次のときは **feed.csv を更新せず、前回のものを残します**。GitHub Actions が「失敗」になり、GitHub からメールが届きます。

| 止まる条件 | 考えられる原因 |
|---|---|
| 元のCSVを取得できない | dfplus.io の出力URLが変わった・チャネルを作り直した |
| 行数が前回の半分以下になった | dfplus.io 側の設定ミス・一時的なエラー |
| bigimage の列が見つからない | dfplus.io で列名を変えた |
| 画像が1枚も変換できない | サイトに接続できない |
| 元のCSVの書式を再現できない | dfplus.io の出力形式が変わった |

画像が一部だけ取得できなかった求人は、no_image.jpg に差し替えます（`config.yaml` の `on_image_error` で変更可）。

---

## 初めて使うときの手順（1回だけ・約20分）

1. **GitHub にリポジトリを作る**：「New repository」→ 名前は `criteo-feed-tool` など → **Public** → 作成。このフォルダの中身を全部アップロード（`.github` フォルダも）。
2. **GitHub Pages をオンにする**：Settings → Pages → Branch を `main`、フォルダを `/docs` → Save。表示されたURLをメモ。
3. **config.yaml を書きかえる**：`public_base_url` を手順2のURLに（最後の `/` は不要）。
4. **1回目を手動で動かす**：Actions → 「Criteoフィード画像変換」→ Run workflow。**数分〜10分ほど**で終わります（画像約900枚）。
5. **確認する**：`https://ユーザー名.github.io/criteo-feed-tool/feed.csv` を開き、bigimage が `…/images/xxxx.jpg` になっていること、その画像URLを開くと写真が出ることを確認。
6. **Criteo の登録を差し替える**：Criteo の担当者に、フィードの取得先を dfplus.io のURLから手順5のURLに変えてもらう。

以降は 6時間ごと（日本時間 2:17 / 8:17 / 14:17 / 20:17）に自動で更新されます。

## 確認のしかた

`https://ユーザー名.github.io/criteo-feed-tool/status.json` を開きます。

| 項目 | 見るところ |
|---|---|
| `ok` | `true` なら正常。`false` なら `message` に理由 |
| `updated_at` | 最後に更新した日時。半日以上前なら止まっている |
| `rows` | 行数。dfplus.io の件数と同じか |
| `images_failed` | 変換できなかった画像の数。`failed_ids` に求人ID |

## よくある変更

| やりたいこと | 書きかえる場所 |
|---|---|
| dfplus.io の出力URLが変わった | `config.yaml` の `source_url` |
| 画像の列名が変わった・増えた | `config.yaml` の `image_columns` |
| 実行の回数・時刻を変える | `.github/workflows/convert-feed.yml` の `cron`（UTC表記。日本時間−9時間） |

## パソコンで試すとき（任意）

```bash
pip install -r requirements.txt
python tests/run_test.py                          # 動作テスト（ネット接続なし）
python tests/run_test.py ダウンロードした.csv       # 本物の CSV でテスト
```
