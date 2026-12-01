# BridgeBase

国土交通省が公開しているオープンデータセット（xROAD）のうち、施設点検データ（橋梁）をAPIから取得し、地図上に一覧表示するプロジェクトです。

## 必要な環境

- Bash
- `curl`
- `jq`
- Python 3
- Webブラウザ

## 使い方

### 1. データを取得する

プロジェクトルートで、取得対象の市区町村コードを引数として指定します。以下を実行すると、`data/raw/<市区町村コード>.json`が出力されます。
橋梁データは5000件ずつ取得され、全体が1つのJSONファイルにまとめられます。

例えば、埼玉県八潮市のデータを取得する場合は以下のとおりです。

```bash
bash scripts/fetch_bridges.sh 112348
```

なお、市区町村コード（全国地方公共団体コード）は総務省が定め公表しているものを用います。
`https://www.soumu.go.jp/denshijiti/code.html`

### 2. データを変換する

プロジェクトルートで以下を実行すると、`data/processed/processed.csv`と`data/processed/processed.geojson`が出力されます。
第一引数には変換するJSONファイルのパスを指定します。

例えば、埼玉県八潮市のデータを変換する場合は以下のとおりです。

```bash
python3 scripts/normalize.py data/raw/112348.json
```

### 3. 地図を表示する

- プロジェクトルートでローカルサーバーを起動

```bash
python3 -m http.server 8000
```

- サーバー起動中にブラウザで `http://localhost:8000/web/` を開く
- ターミナルで `Ctrl + C` で停止

## rawデータのスナップショットを取得する

データベースへ取り込むためのrawデータは、取得ごとのスナップショットとマニフェストとして保存します。
保存方式は[rawデータの保存方式と保持期間](docs/architecture/raw-data-storage.md)、取得範囲は[取得範囲の識別と未観測判定](docs/architecture/fetch-scope-and-observation.md)に従います。

事前に依存パッケージをインストールします。

```bash
pip install -r requirements.txt
```

取得範囲を1つ指定して取得します。

```bash
python3 scripts/fetch_snapshot.py -n           # 全国
python3 scripts/fetch_snapshot.py -p 11        # 都道府県（埼玉県）
python3 scripts/fetch_snapshot.py -m 112348    # 市区町村（八潮市）
```

`data/snapshots/<範囲の種類>/<範囲コード>/`に、次の2つのファイルが出力されます。

- `<取得開始日時>_bridges.jsonl.zst`：APIの応答を1行1レコードで書き出し、zstdで圧縮したスナップショット
- `<取得開始日時>_bridges.manifest.json`：取得範囲、取得日時、件数、正常な全件取得かどうか、SHA-256などを記録したマニフェスト

正常な全件取得にならなかった場合も、マニフェストの`is_complete`を`false`にして保存し、終了コード1で終了します。
市区町村単位で取得すると、取得できない橋梁があることを警告します。
`--endpoint bridges/lastest`で、最新情報のエンドポイントから取得することもできます。

スナップショットがマニフェストと一致することは、次のコマンドで確かめます。

```bash
python3 scripts/verify_snapshot.py data/snapshots/municipality/112348/*.manifest.json
```

`data/snapshots/`はGitでは管理しません。

## ディレクトリ構成

```text
.
├── data/ # 未整形・変換後のデータ
│   ├── raw/ # APIから取得したJSON
│   ├── processed/ # 整形後のcsv・GeoJSON
│   └── snapshots/ # rawデータのスナップショットとマニフェスト（Git管理外）
├── db/ # データベースの定義
├── docs/ # 要件・設計・調査の文書
├── scripts/ # データ取得・変換スクリプト
│   └── investigations/ # 調査用スクリプト
├── tests/ # テスト
└── web/ # 地図表示用フロントエンド
```
