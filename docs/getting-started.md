# はじめての使い方

Googleスプレッドシート全体の数式・構造をJSONに取り出し，必要なら人が指定した見出しも加える手順．WindowsではPowerShell 7，macOS・Linuxではsh，bash，zshで実行できる．Windows PowerShell 5.1ではリダイレクト時にJSONの文字コードが変わるため，PowerShell 7を使う．このツールは元のシートを変更しない．

## 1. 必要なもの

- このリポジトリのファイル一式と，インターネット接続．
- [uv](https://docs.astral.sh/uv/getting-started/installation/)．未導入なら，人が公式の手順で導入する．インストール用スクリプトの実行をAIに任せない．
- Google Cloudのプロジェクトと，対象シートに閲覧権限を持つサービスアカウント．個人Googleアカウントでの対話ログインには対応していない．

## 2. Google側の準備

既にサービスアカウントの鍵と閲覧権限を設定済みなら，この節は飛ばしてよい．

1. Google Cloudのプロジェクトで[Google Sheets APIを有効にする](https://developers.google.com/workspace/guides/enable-apis)．
2. サービスアカウントを用意し，そのメールアドレスをGoogle Cloudの管理画面で確認する．詳しくは[gspreadの認証ガイド](https://docs.gspread.org/en/latest/oauth2.html#for-bots-using-service-account)を参照する．
3. 対象のスプレッドシートの「共有」から，そのメールアドレスを閲覧者として追加する．別の文書をたどる場合は，参照先にも閲覧権限が必要となる．
4. サービスアカウントのJSON鍵を，Windowsでは `%APPDATA%\gspread\service_account.json` に置く．macOS・Linuxでは `~/.config/gspread/service_account.json` に置く．

鍵は本人確認に使う秘密情報である．リポジトリに入れたり，他の人やAIに貼り付けたりしない．組織のポリシーで鍵の作成が制限されている場合は，管理者に設定方法を確認する．

## 3. 環境を準備する

使用するシェルの例を選び，リポジトリを置いたフォルダに移動する．パスは実際の場所に置き換える．

```powershell
cd "C:\path\to\spsheet-get"
uv --version
uv sync --locked
```

macOS・Linuxのsh，bash，zshでは次のようにする．

```sh
cd "/path/to/spsheet-get"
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

## 5. 全シートの数式・構造を抽出する

既定でスプレッドシートの全シートを調べ，数式を相対参照でまとめてJSONに出力する．通常のセル値は取得しない．出力には数式の位置・パターン，シート名，依存関係，エラー種別などが含まれる．

```powershell
New-Item -ItemType Directory -Path output -Force | Out-Null
$OutputPath = "output/structure.json"
if (Test-Path $OutputPath) { throw "出力先が既にあります: $OutputPath" }
uv run --locked --no-sync python -P -m spsheet_get.structure "ここにスプレッドシートID" > $OutputPath
$LASTEXITCODE
```

macOS・Linuxでは次のように実行する．出力ファイルが既にある場合は上書きせず失敗する．

```sh
mkdir -p output
(
set -C
spsheet_output="output/structure.json"
if uv run --locked --no-sync python -P -m spsheet_get.structure "ここにスプレッドシートID" > "$spsheet_output"; then
  spsheet_exit_code=0
else
  spsheet_exit_code=$?
fi
printf '終了コード: %s\n' "$spsheet_exit_code"
)
```

`set -C` は括弧内で既存ファイルへの上書きを抑止する．各例の出力名は固定なので，2回目以降や別の例を実行するときは `output` のファイル名を変更する．

終了コードが `0` なら完了である．出力JSONにはスプレッドシートIDやシート名，数式中の文字列・URL，入力規則・条件付き書式の条件値が含まれる．条件値や数式の文字列には人名などが含まれ得る．`--mask-ids` はIDを置き換えるが，それ以外の機密情報は検出しない．共有前に「8. 結果を確認する」で内容を確認する．

## 6. 見出しをCLIで追加する

見出しがある範囲が分かっていれば，`--header` を必要な範囲の数だけ付けて全シートの数式・構造と一緒に出力できる．出力ファイル名は既存ファイルと重ならないようにする．

```powershell
$OutputPath = "output/structure-with-headers.json"
if (Test-Path $OutputPath) { throw "出力先が既にあります: $OutputPath" }
uv run --locked --no-sync python -P -m spsheet_get.structure "ここにスプレッドシートID" `
  --header "'Sheet1'!A1:D1" `
  --header "'別シート'!A1:D1" > $OutputPath
$LASTEXITCODE
```

macOS・Linuxでは次のようにする．

```sh
mkdir -p output
(
set -C
spsheet_output="output/structure-with-headers.json"
if uv run --locked --no-sync python -P -m spsheet_get.structure "ここにスプレッドシートID" \
  --header "'Sheet1'!A1:D1" \
  --header "'別シート'!A1:D1" > "$spsheet_output"; then
  spsheet_exit_code=0
else
  spsheet_exit_code=$?
fi
printf '終了コード: %s\n' "$spsheet_exit_code"
)
```

シート名と範囲は実際のものに置き換える．取得するのは指定範囲だけで，直接入力値または数式結果の文字列型だけが `headers` に加わる．数値・真偽値も含めたい場合や，どのセルを含めるか画面で確認したい場合は次の画面を使う．出力には指定した見出しの値のほか，スプレッドシートID・シート名・数式内の文字列やURLも含まれることがある．AIや他者に渡す前にJSONを開いて確認する．

## 7. 人がセルを画面で確認して追加する

見出しの位置が分からない場合や，ID・名前・点数のような少量の値を渡したい場合に，人が表で内容を確認し，共有してよいセルを選べる．次のコマンドを人が実行するか，AIに画面の起動を依頼する．AIはID・シート・範囲を入力したり，画面の内容を確認したり，セル選択や承認を代行したりしない．

確認画面のコマンド（Windows PowerShell 7）：

```powershell
uv run --locked --no-sync python -P -m spsheet_get.review_cells
```

macOS・Linuxでも同じコマンドをターミナルで実行する．

1. 上の欄にスプレッドシートのIDまたはURLを貼り付ける（Enterか「読み込む」でも可）．シート一覧が左に出て，最初のシートの先頭部分が表に表示される．
2. 左のシート名をクリックして対象のシートを切り替える．別の範囲を見たいときは「◀ 前の行」「次の行 ▶」「見出し行」を使うか，範囲欄にA1形式（例：`A1:D10`）を入れて「表示」を押す．1回の表示は最大200セルで，選択はシートや範囲を切り替えても残る．
3. 取り込むセルをクリック・ドラッグで選ぶ．行番号や列の見出しをクリックすると行・列ごと選べる．空欄とエラーは選べない．名前やIDは，「文字列を仮名にして取り込む」にチェックを入れてから選ぶと，保存時に `〈仮名1〉` のように置き換わる（同じ文字列は同じ仮名，元の値は保存されない）．見出しはチェックを外して選ぶ．
4. 「保存…」を押すと，AIへ渡すJSONに含まれる値の一覧が表示される．仮名化した値はここで仮名になっている．内容を確認して保存先を選ぶ．保存先は既定で `output`（Git管理外）で，既存のファイルは上書きしない．保存せずに画面を閉じるときは確認が出る．
5. 保存後に表示されるコマンド（または次のコマンド）で，保存した1つのファイルを指定し，構造情報と合わせる．IDとファイル名は実際のものに置き換える．

```powershell
$OutputPath = "output/structure-reviewed.json"
if (Test-Path $OutputPath) { throw "出力先が既にあります: $OutputPath" }
uv run --locked --no-sync python -P -m spsheet_get.structure "ここにスプレッドシートID" --reviewed-cells output/reviewed-cells.json > $OutputPath
$LASTEXITCODE
```

macOS・Linuxでの実行例：

```sh
mkdir -p output
(
set -C
spsheet_output="output/structure-reviewed.json"
if uv run --locked --no-sync python -P -m spsheet_get.structure "ここにスプレッドシートID" \
  --reviewed-cells output/reviewed-cells.json > "$spsheet_output"; then
  spsheet_exit_code=0
else
  spsheet_exit_code=$?
fi
printf '終了コード: %s\n' "$spsheet_exit_code"
)
```

出力名は例のままでは再利用できないため，2回目以降は別名にする．画面で保存するときも既存のファイルを選ばず，新しい名前を使う．選択したセルの値は承認ファイルと構造出力の両方に残るので，共有先を確認する．`--reviewed-cells` は保存済みデータを取り込み，追加でセル値を取得しない．

入力規則・条件付き書式の条件値は既定で出力される．`--include-setting-values` は従来互換のため残しているが，指定は不要である．`IMPORTRANGE` の参照先を調べるときは，参照先IDを確認し，`--follow-id "参照先ID"` を指定する．`--follow-id` は人が実行する．`--mask-ids` は出力中のスプレッドシートIDを伏せる．AI向けのルールは [AGENTS.md](../AGENTS.md) に記載している．同じOSアカウントでの運用ルールは技術的なアクセス制御ではない．

## 8. 結果を確認する

AIへ渡す前に，JSONに含まれるシート由来の文字列を一覧で確認する．JSONを読むだけで，Sheetsへは接続しない．

```powershell
uv run --locked --no-sync python -P -m spsheet_get.review_output output/structure.json
```

文書名，シート名，数式内の文字列，入力規則・条件付き書式の値，見出し，承認済みセル値，IDが出どころ別に並ぶ．メール・電話番号・長い数字列・URLらしい値は先頭に `⚠` が付く．各区分は40件までの表示で，`--all` で全件，`--limit N` で件数を変えられる．名前などは自動では見分けられないので，一覧を目で確認する．「このツールが知らない項目」と表示された場合は，その項目をJSONで直接確認する．問題がなければJSONをAIに渡す．気になる値があれば渡さず，確認画面で仮名化して取り込み直す．

`output` 内のJSONをテキストエディタで開く場合の，主な項目は次のとおり．

| 項目 | 内容 |
| --- | --- |
| `sheets` | シートの名前・行列数と，各シートの抽出結果． |
| `formulas` | 似た数式を相対参照でまとめたものと，実際に数式があるセルの範囲． |
| `errors` | エラーになっているセルの種別・範囲・件数．エラーのメッセージは含まない． |
| `dependencies` | 読み取れたシート間参照や `IMPORTRANGE` の参照先． |
| `formula_analysis_issues` | 解析できなかった式の位置と理由． |
| `unfollowed_import_ids` / `failed_imports` | たどっていない参照先 / 取得に失敗した参照先． |

通常の入力値や数値・文字列の計算結果は取得しない．ただし，人が指定した見出しや承認したセルに加えて，数式中の文字列・URL，入力規則・条件付き書式の条件値，文書名，シート名は出力に残る．条件値や数式の文字列には人名などが含まれ得る．`--mask-ids` はIDだけを伏せるものであり，その他の機密情報は検出しない．AIや第三者に渡す前に内容を確認する．Gitの除外設定はファイルを他者から隠す機能ではない．

解析はGoogle Sheetsの全構文を網羅せず，動的な参照や配列数式の展開範囲は確定できない場合がある．出力は設計の確認材料であり，業務上の正しさを自動的に証明するものではない．

## うまく動かないとき

- `uv` が見つからない：[公式の手順](https://docs.astral.sh/uv/getting-started/installation/)で人が導入し，PowerShellまたはターミナルで `uv --version` を確認する．
- `FileNotFoundError`：鍵の配置先とファイル名を確認する．
- `APIError`：例として `Extraction failed: APIError (HTTP 403)` のように，HTTP status が分かる場合は表示する．レスポンス本文やURLは表示しないため，statusだけで詳細な原因までは特定できない．ID，サービスアカウントへの共有，Google Sheets APIの有効化を確認する．
- 確認画面が起動しない：画面表示環境と，uvが使うPythonのTk対応を確認する．見出し文字列はCLIの `--header` でも取得できる．
- 実行に時間がかかる：通常はシートごとに1回で取得する．500行を超える範囲で503が返ると全範囲を1回再試行し，再試行後も503/504またはタイムアウトなら500行ずつに分割する．504やタイムアウトは再試行せず分割する．分割後もエラーになる場合はそのエラーが表示される．常に小分けにする場合は `--chunk-rows 500` を指定する．
- 終了コードが0以外，またはJSONが空・途中まで：表示されたエラーを確認する．終了コード0以外は成功ではない．失敗時に部分ファイルが残ることがあるため，その内容を成功扱いせず，別の出力名で再実行する．例の出力先は既存ファイルを上書きしない．

