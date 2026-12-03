# はじめての使い方

Googleスプレッドシートの構造をJSONに取り出す手順．例はWindowsの[PowerShell 7](https://learn.microsoft.com/ja-jp/powershell/scripting/install/installing-powershell-on-windows)で実行する．Windows PowerShell 5.1では，リダイレクト時にJSONの文字コードが変わる．このツールは元のシートを変更しない．

## 1. 必要なもの

- このリポジトリのファイル一式と，インターネット接続．
- [uv](https://docs.astral.sh/uv/getting-started/installation/)．このプロジェクトはPython 3.14以上を使う．
- Google Cloudのプロジェクトと，対象シートに閲覧権限を持つサービスアカウント．個人Googleアカウントでの対話ログインには対応していない．

## 2. Google側の準備

既にサービスアカウントの鍵と閲覧権限を設定済みなら，この節は飛ばしてよい．

1. Google Cloudのプロジェクトで[Google Sheets APIを有効にする](https://developers.google.com/workspace/guides/enable-apis)．
2. サービスアカウントを用意し，そのメールアドレスをGoogle Cloudの管理画面で確認する．詳しくは[gspreadの認証ガイド](https://docs.gspread.org/en/latest/oauth2.html#for-bots-using-service-account)を参照する．
3. 対象のスプレッドシートの「共有」から，そのメールアドレスを閲覧者として追加する．別の文書をたどる場合は，参照先にも閲覧権限が必要となる．
4. サービスアカウントのJSON鍵を，Windowsでは `%APPDATA%\gspread\service_account.json` に置く．macOS・Linuxでは `~/.config/gspread/service_account.json` に置く．

鍵は本人確認に使う秘密情報である．リポジトリに入れたり，他の人やAIに貼り付けたりしない．組織のポリシーで鍵の作成が制限されている場合は，管理者に設定方法を確認する．

## 3. 環境を準備する

PowerShell 7を開き，リポジトリを置いたフォルダに移動する．パスは実際の場所に置き換える．

```powershell
cd "C:\path\to\spsheet-get"
uv --version
uv sync --locked
```

`uv sync --locked` は，ロックファイルに記録された依存関係を，このフォルダ内の仮想環境へ用意する．初回はダウンロードが発生する．

## 4. スプレッドシートIDを確認する

ブラウザで対象のシートを開くと，URLは次の形になっている．`/d/` と `/edit` の間がIDである．

```text
https://docs.google.com/spreadsheets/d/ここがスプレッドシートID/edit
```

IDをコピーする．

## 5. 構造を抽出する

以下の `ここにスプレッドシートID` をコピーしたIDに置き換える．`output` フォルダはGitの追跡対象から除外される．

```powershell
New-Item -ItemType Directory -Path output -Force | Out-Null
uv run --locked --no-sync python -m spsheet_get.structure "ここにスプレッドシートID" > output/structure.json
$LASTEXITCODE
```

最後の値が `0` なら完了である．`output/structure.json` に結果が保存される．同じコマンドは既存ファイルを上書きするため，結果を残す場合は別のファイル名を指定する．失敗時も出力ファイルができることがあるので，終了コードを確認する．

## 6. 必要な情報を追加する

セルの見出しは既定では取得しない．見出しがある場所が分かっている場合だけ，範囲を指定する．次は `Sheet1` のA1〜D1を取得する例である．直接入力または数式の結果が文字列のセルを取得する．数値の見出しは取得しない．

```powershell
uv run --locked --no-sync python -m spsheet_get.structure "ここにスプレッドシートID" --header "'Sheet1'!A1:D1" > output/with-headers.json
$LASTEXITCODE
```

`IMPORTRANGE` の参照先は既定では開かない．参照先の閲覧が許可されているときは，そのIDを `--follow-id "参照先ID"` で指定する．複数ある場合はオプションを繰り返す．`--mask-ids` を付けると，出力中のスプレッドシートIDを伏せる．

## 7. 結果を確認する

`output` 内のJSONをテキストエディタで開く．主な項目は次のとおり．

| 項目 | 内容 |
| --- | --- |
| `sheets` | シートの名前・行列数と，各シートの抽出結果． |
| `formulas` | 似た数式を相対参照でまとめたものと，実際に数式があるセルの範囲． |
| `errors` | エラーになっているセルの種別・範囲・件数．エラーのメッセージは含まない． |
| `dependencies` | 読み取れたシート間参照や `IMPORTRANGE` の参照先． |
| `formula_analysis_issues` | 解析できなかった式の位置と理由． |
| `unfollowed_import_ids` / `failed_imports` | たどっていない参照先 / 取得に失敗した参照先． |

通常の入力値や数値・文字列の計算結果は取得しない．ただし，指定した見出しは取得し，数式中の文字列・URL，文書名，シート名は出力に残る．`--mask-ids` はIDだけを伏せるものであり，その他の機密情報は検出しない．AIや第三者に渡す前に内容を確認する．Gitの除外設定はファイルを他者から隠す機能ではない．

解析はGoogle Sheetsの全構文を網羅せず，動的な参照や配列数式の展開範囲は確定できない場合がある．出力は設計の確認材料であり，業務上の正しさを自動的に証明するものではない．

## うまく動かないとき

- `uv` が見つからない：インストールとPowerShellの再起動を確認する．
- `FileNotFoundError`：鍵の配置先とファイル名を確認する．
- `APIError`：シートのID，サービスアカウントへの共有，Google Sheets APIの有効化を確認する．この表示だけでは原因を特定できない．
- 実行に時間がかかる：シートの設定行数を分割して読み取るため，行数が多いとAPI呼び出しも増える．

