# スプレッドシートの構造抽出

Googleスプレッドシート全体の構成・数式・エラー種別・入力規則・条件付き書式・名前付き範囲・依存関係を，読み取り専用でJSONに出力する．通常セル値は取得しないが，人が指定した見出し範囲は追加できる．uvとGoogleのサービスアカウントを利用する．

初めて使う場合は[はじめての使い方](docs/getting-started.md)を参照する．AIで使う場合の準備は[AIエージェント向けインストールガイド](docs/agent-installation.md)，操作ルールは[SKILL.md](.agents/skills/spsheet-get/SKILL.md)を参照する．

AIによる操作は [AGENTS.md](AGENTS.md) に従う．通常のセル値など取得・開示の範囲を広げる操作は人が行う．同じOSアカウントでは，このルールによる抑止は技術的なアクセス制御ではない．

以下はWindowsのPowerShell 7で実行する例である．

```powershell
uv sync --locked
uv run --locked --no-sync python -P -m spsheet_get.structure スプレッドシートID > structure.json
```

`-P` は作業ディレクトリを `sys.path` に加えない指定で，作業ディレクトリ内の `gspread.py` などによる依存モジュールの差し替えを防ぐ．付けたまま実行する．

1万文字を超える数式は解析せず，`formula_analysis_issues` に `formula_too_long` として記録する．

失敗時は例外型と取得できたHTTP statusを標準エラーに表示する．レスポンス本文やURLは表示しない．

## 認証

対象のスプレッドシートをサービスアカウントに閲覧者として共有し，gspreadの既定の場所にサービスアカウントのJSON鍵を配置する．このツールはSheetsの読み取り専用スコープを使用し，シートやGASを変更しない．鍵の内容は出力しない．認証設定の詳細は [gspreadの認証ガイド](https://docs.gspread.org/en/latest/oauth2.html#for-bots-using-service-account) を参照する．

## 取得内容とオプション

- 数式・構造は既定で全シートから取得する．通常セルの直接入力値や計算結果は取得しない．セルのエラー種別は取得するが，エラーメッセージは取得しない．
- 数式内の文字列・URL，入力規則・条件付き書式の条件値，スプレッドシート名，シート名，名前付き範囲名はそのまま出力する．条件値や数式の文字列には人名などが含まれ得るため，共有前に確認する．
- 入力規則・条件付き書式の条件値は既定で出力する．`--include-setting-values` は従来互換のため残しているが，通常は指定不要である．設定の式は保持し，入力規則の説明文は取得しない．
- 見出しも出力したい場合は，人が範囲を指定して `--header "'Sheet1'!A1:D1"` を付ける．複数範囲を指定でき，式・構造は全シートから取得したうえで，指定した範囲の直接入力値または計算結果のうち文字列型だけが `headers` に加わる．
- `--mask-ids` は対象・判明した取込元のスプレッドシートIDを出力上の番号に置き換える．それ以外の機密情報を検出する機能ではない．
- `--follow-id 取込元ID` を指定すると，そのIDが `IMPORTRANGE` で参照されている場合だけ再帰的に読み取る．許可するIDごとに繰り返し指定する．参照先に閲覧権限が必要．
- 数式・入力規則の取得は既定でシートごとに全行を1回で読む．500行以下では自動分割しない．500行を超えるシートで503が返ると，全範囲を1回再試行し，再試行も503/504またはタイムアウトなら500行ずつに分割する．504またはタイムアウトの場合は再試行せず分割する．他のエラーや分割後のエラーはそのまま報告される．`--chunk-rows N` を明示すると，全範囲取得や自動fallbackを使わず，常にN行ずつ読む．

`errors` はエラーの種別・セル範囲・件数を示す．`formulas` は式の位置を基準に相対参照を正規化して集約した結果で，`ranges` は実際に式が入力された位置，`formula` は代表式，`normalized` は比較用の表現である．`ARRAYFORMULA` などが計算結果を展開する範囲は示さない．欠落や不整合の判定はこの出力と業務上の構造を照合して行う．

依存関係は静的に読めるシート参照と `IMPORTRANGE` を記録する．`INDIRECT`・`OFFSET` などを使う動的参照は別に示す．複雑な式や文字列で組み立てられる参照先は自動的に確定できない．検出した未対応の式は `formula_analysis_issues` に位置と理由を記録し，異なる位置の式を無理に同一グループへまとめない．未対応の構文がすべて検出されるとは限らない．`unfollowed_import_ids` は参照が見つかったが取得しなかったIDを，`failed_imports` は取得に失敗した参照先を示す．

### 全シートの数式と，指定した見出しをまとめて出す

`--header` は繰り返し指定できる．例えば2枚のシートの見出しを含める場合は，次のようにする．スプレッドシート全体の数式・構造も同時に取得する．

```powershell
New-Item -ItemType Directory -Path output -Force | Out-Null
$OutputPath = "output/structure-with-headers.json"
if (Test-Path $OutputPath) { throw "出力先が既にあります: $OutputPath" }
uv run --locked --no-sync python -P -m spsheet_get.structure "スプレッドシートID" `
  --header "'Sheet1'!A1:D1" `
  --header "'別シート'!A1:D1" > $OutputPath
```

`--header` が値を追加取得するのは指定した範囲だけで，文字列型に限る．数値・真偽値の見出しも含めたい場合や，範囲内のセルを見て選びたい場合は，次の確認画面を使う．出力JSONには選択値が入るため，まず人が内容を確認し，AIに渡す前に不要な値がないか確かめる．シート名，数式中の文字列やURL，スプレッドシートIDも出力に含まれることがある．

## 人がセルを確認して取り込む

見出しを探す場合など，通常のセル値を確認したいときに使う画面である．人が次のコマンドを実行できる．AIに起動を依頼することもできるが，その後の入力・確認・選択・保存は人が行う．

```powershell
uv run --locked --no-sync python -P -m spsheet_get.review_cells
```

スプレッドシートIDを入力し，シートを選んで範囲（例：`A1:D10`）を追加する．1回の範囲は最大200セルで，複数シート・範囲をまとめて候補にできる．候補を確認して共有するセルを選び，「全選択」「全解除」で選択を調整してから，まとめて1つのJSONに保存する．保存先はGit管理外の `output/` を推奨する．選んだ値は数値・真偽値を含み，選ばなかった値は保存されない．画面を閉じると保存しない．

承認済みファイルを構造出力に含めるには，次を実行する．AIは人が確認・承認したファイルのみを利用する．同じスプレッドシートIDに対して取り込み，このオプション自体はセル値を追加取得しない．

```powershell
uv run --locked --no-sync python -P -m spsheet_get.structure スプレッドシートID --reviewed-cells output/reviewed-cells.json > output/structure-reviewed.json
```

保存先のJSONには選んだセルの値が含まれる．構造出力とともに共有先を確認し，既存ファイルを上書きしない．

## テスト

```powershell
uv run --locked --no-sync python -m unittest discover -s tests -v
```

テストは合成データとモックを使用し，Googleには接続しない．
