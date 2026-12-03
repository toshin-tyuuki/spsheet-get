# スプレッドシートの構造抽出

Googleスプレッドシートの構成・数式・エラー種別・入力規則・条件付き書式・名前付き範囲・依存関係を，読み取り専用でJSONに出力する．Python 3.14以上とuv，Googleのサービスアカウントを利用する．

初めて使う場合は[はじめての使い方](docs/getting-started.md)を参照する．AI向けの手順は[SKILL.md](.agents/skills/spsheet-get/SKILL.md)にまとめている．

以下はWindowsのPowerShell 7で実行する例である．

```powershell
uv sync --locked
uv run --locked --no-sync python -m spsheet_get.structure スプレッドシートID > structure.json
```

## 認証

対象のスプレッドシートをサービスアカウントに閲覧者として共有し，gspreadの既定の場所にサービスアカウントのJSON鍵を配置する．このツールはSheetsの読み取り専用スコープを使用し，シートやGASを変更しない．鍵の内容は出力しない．認証設定の詳細は [gspreadの認証ガイド](https://docs.gspread.org/en/latest/oauth2.html#for-bots-using-service-account) を参照する．

## 取得内容とオプション

- 数式は取得時に `userEnteredValue.formulaValue` のみに限定する．通常のセルへの直接入力値と，数値・文字列などの計算結果は取得しない．セルのエラー種別を取得し，エラーメッセージは取得しない．ただし `--header` で指定した見出し範囲は例外として，計算後の文字列も取得する．
- 数式内の文字列・URL，スプレッドシート名，シート名，名前付き範囲名はそのまま出力する．これらに機密が含まれる場合は，外部へ渡す前に確認する．
- 入力規則・条件付き書式の条件値は既定で伏せる．設定値も必要なら `--include-setting-values` を付ける．設定の式は保持し，入力規則の説明文は取得しない．
- 指定した見出し範囲の直接入力値と計算結果のうち，文字列だけを別途取得するには `--header "'Sheet1'!A1:D1"` を付ける．繰り返し指定できる．通常セル値を含む広い範囲を指定しない．
- `--mask-ids` は対象・判明した取込元のスプレッドシートIDを出力上の番号に置き換える．それ以外の機密情報を検出する機能ではない．
- `--follow-id 取込元ID` を指定すると，そのIDが `IMPORTRANGE` で参照されている場合だけ再帰的に読み取る．許可するIDごとに繰り返し指定する．参照先に閲覧権限が必要．
- 通信量を調整する場合は `--chunk-rows 500` のように指定する．行数が大きいシートは多数のAPI呼び出しが必要になる．

`errors` はエラーの種別・セル範囲・件数を示す．`formulas` は式の位置を基準に相対参照を正規化して集約した結果で，`ranges` は実際に式が入力された位置，`formula` は代表式，`normalized` は比較用の表現である．`ARRAYFORMULA` などが計算結果を展開する範囲は示さない．欠落や不整合の判定はこの出力と業務上の構造を照合して行う．

依存関係は静的に読めるシート参照と `IMPORTRANGE` を記録する．`INDIRECT`・`OFFSET` などを使う動的参照は別に示す．複雑な式や文字列で組み立てられる参照先は自動的に確定できない．検出した未対応の式は `formula_analysis_issues` に位置と理由を記録し，異なる位置の式を無理に同一グループへまとめない．未対応の構文がすべて検出されるとは限らない．`unfollowed_import_ids` は参照が見つかったが取得しなかったIDを，`failed_imports` は取得に失敗した参照先を示す．

## テスト

```powershell
uv run --locked --no-sync python -m unittest discover -s tests -v
```

テストは合成データとモックを使用し，Googleには接続しない．
