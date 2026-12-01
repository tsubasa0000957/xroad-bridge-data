#!/bin/bash
set -euo pipefail

CITY_CODE=${1:-}
PAGE_SIZE=5000
OFFSET=0

if [ -z "$CITY_CODE" ]; then
  echo "使い方: bash scripts/fetch_bridges.sh <市区町村コード>" >&2
  exit 1
fi

# 政令市の市区町村コード。行政区のコードで登録された橋梁は、政令市のコードでは取得できない
DESIGNATED_CITY_CODES=(
  011002 041009 111007 121002 141003
  141305 141500 151009 221007 221309
  231002 261009 271004 271403 281000
  331007 341002 401005 401307 431001
)

echo "注意: 市区町村単位の取得には、市区町村コードが空の橋梁は含まれません" >&2
for DESIGNATED_CITY_CODE in "${DESIGNATED_CITY_CODES[@]}"; do
  if [ "$CITY_CODE" = "$DESIGNATED_CITY_CODE" ]; then
    echo "注意: ${CITY_CODE}は政令市です。行政区のコードで登録された橋梁は含まれません。漏れなく取得するには都道府県単位で取得してください" >&2
  fi
done

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
PROJECT_ROOT=$(cd "${SCRIPT_DIR}/.." && pwd)

RAW_DIR="${PROJECT_ROOT}/data/raw"
RAW_FILE="${RAW_DIR}/${CITY_CODE}.json"

mkdir -p "${RAW_DIR}"

# 一時ディレクトリで作業
WORK_DIR=$(mktemp -d "${RAW_DIR}/.fetch-${CITY_CODE}.XXXXXX")
trap 'rm -rf "${WORK_DIR}"' EXIT
WORK_FILE="${WORK_DIR}/combined.json"
PAGE_FILE="${WORK_DIR}/page.json"
MERGED_FILE="${WORK_DIR}/merged.json"

curl -fsS -o "${WORK_FILE}" \
  "https://road-structures-db.mlit.go.jp/xROAD/api/v1/bridges?city=${CITY_CODE}&limit=${PAGE_SIZE}&offset=${OFFSET}"

TOTAL_COUNT=$(jq '.resultset.count' "${WORK_FILE}")
FETCHED_COUNT=$(jq '.result | length' "${WORK_FILE}")

while [ "${FETCHED_COUNT}" -lt "${TOTAL_COUNT}" ]; do
  OFFSET=${FETCHED_COUNT}

  curl -fsS -o "${PAGE_FILE}" \
    "https://road-structures-db.mlit.go.jp/xROAD/api/v1/bridges?city=${CITY_CODE}&limit=${PAGE_SIZE}&offset=${OFFSET}"

  PAGE_COUNT=$(jq '.result | length' "${PAGE_FILE}")

  if [ "${PAGE_COUNT}" -eq 0 ]; then
    echo "データ取得が途中で停止しました: ${FETCHED_COUNT}/${TOTAL_COUNT}件" >&2
    exit 1
  fi

  jq -s '.[0].result += .[1].result | .[0]' \
    "${WORK_FILE}" "${PAGE_FILE}" > "${MERGED_FILE}"

  mv "${MERGED_FILE}" "${WORK_FILE}"

  FETCHED_COUNT=$(jq '.result | length' "${WORK_FILE}")
  echo "取得済: ${FETCHED_COUNT}/${TOTAL_COUNT}件"
done

if [ "${FETCHED_COUNT}" -ne "${TOTAL_COUNT}" ]; then
  echo "取得件数が一致しません: ${FETCHED_COUNT}/${TOTAL_COUNT}件" >&2
  exit 1
fi

jq . "${WORK_FILE}" > "${MERGED_FILE}"
mv "${MERGED_FILE}" "${RAW_FILE}"

echo "取得完了: ${FETCHED_COUNT}件"
