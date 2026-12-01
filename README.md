# BridgeBase

国土交通省が公開しているオープンデータセット（xROAD）のうち、施設点検データ（橋梁）をAPIから取得し、地図上に一覧表示するプロジェクトです。

## 必要な環境

- Bash
- `curl`
- `jq`
- Python 3
- Webブラウザ
- Docker、Docker Compose（データベースを使う場合）

## データベース（PostgreSQL／PostGIS）を起動する

`compose.yaml`で、PostgreSQL 18／PostGIS 3.6のデータベースを起動します。開発環境と本番環境（ホームサーバー）で同じ定義を使い、違いは`.env`だけで切り替えます。
Docker（WindowsではDocker Desktop）とDocker Composeが必要です。

### 1. 接続情報を設定する

```bash
cp .env.example .env
```

`.env`の`POSTGRES_PASSWORD`を変更します。`.env`はGitで管理しません。
既定では、データベースはこのマシンの`127.0.0.1:5432`だけで待ち受けます。

### 2. 起動する

```bash
docker compose up -d
docker compose ps    # STATUSが healthy になるまで待つ
```

### 3. 動作を確認する

PostGISのバージョンを確認します。

```bash
docker compose exec db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT postgis_full_version();"'
```

ER設計のテーブル定義を適用する場合は、次を実行します。

```bash
docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1' < db/schema_draft.sql
```

### 4. 停止・初期化する

```bash
docker compose down       # 停止する。データはボリュームに残る
docker compose down -v    # 停止し、データも削除する（元に戻せない）
```

データは`POSTGRES_VOLUME_NAME`で指定したDockerボリューム（既定は`bridgebase-db-data`）に保存されます。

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

## ディレクトリ構成

```text
.
├── data/ # 未整形・変換後のデータ
│   ├── raw/ # APIから取得したJSON
│   └── processed/ # 整形後のcsv・GeoJSON
├── scripts/ # データ取得・変換スクリプト
└── web/ # 地図表示用フロントエンド
```
