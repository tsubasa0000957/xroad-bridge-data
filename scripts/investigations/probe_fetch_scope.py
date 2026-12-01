import argparse
import json
import logging
import time
from datetime import datetime
from pathlib import Path

import requests

BRIDGES_API_URL = "https://road-structures-db.mlit.go.jp/xROAD/api/v1/bridges"
INVESTIGATION_DATA_DIR = Path("data/28_investigate")
PAGE_SIZE = 5000
SMALL_PAGE_SIZE = 100
MAX_ATTEMPTS = 3
REQUEST_INTERVAL_SECONDS = 0.3

# 政令市本体と、その行政区の市区町村コードの組
DESIGNATED_CITY_PAIRS = [
    ("111007", "さいたま市", "111023", "さいたま市北区"),
    ("141003", "横浜市", "141011", "横浜市鶴見区"),
]
# 並び順と境界の確認に使う隣接市区町村（埼玉県八潮市と東京都足立区）
ADJACENT_MUNICIPALITIES = ("112348", "131211")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="取得範囲の決定に必要なxROAD APIの挙動を確認する"
    )
    parser.add_argument(
        "--skip-prefectures",
        action="store_true",
        help="47都道府県の件数確認を省略する",
    )
    return parser.parse_args()


def fetch_page(params: dict) -> dict:
    last_error: Exception | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = requests.get(BRIDGES_API_URL, params=params, timeout=60)
            response.raise_for_status()
            page = response.json()
            if page.get("resultset", {}).get("is_error"):
                raise RuntimeError(f"APIがエラーを返しました: {page['resultset']}")
            return page
        except (requests.RequestException, ValueError, RuntimeError) as error:
            last_error = error
            logging.warning("再試行します: attempt=%d, params=%s", attempt, params)
            time.sleep(attempt * 3)
    raise RuntimeError(f"取得に失敗しました: params={params}") from last_error


def fetch_count(**filters: str) -> int:
    page = fetch_page({"limit": 1, "offset": 0, **filters})
    time.sleep(REQUEST_INTERVAL_SECONDS)
    return int(page["resultset"]["count"])


def fetch_ids(page_size: int, **filters: str) -> list[str]:
    ids: list[str] = []
    offset = 0
    while True:
        page = fetch_page({"limit": page_size, "offset": offset, **filters})
        result = page["result"]
        ids.extend(record["shisetsu_id"] for record in result)
        offset += len(result)
        time.sleep(REQUEST_INTERVAL_SECONDS)
        if not result or offset >= int(page["resultset"]["count"]):
            return ids


def probe_prefecture_partition() -> dict:
    nationwide = fetch_count()
    prefectures = {
        f"{code:02d}": fetch_count(pref=f"{code:02d}") for code in range(1, 48)
    }
    total = sum(prefectures.values())
    logging.info("全国件数=%d, 47都道府県の合計=%d", nationwide, total)
    return {
        "nationwide_count": nationwide,
        "prefecture_counts": prefectures,
        "prefecture_total": total,
        "is_exact_partition": nationwide == total,
    }


def probe_designated_cities() -> list[dict]:
    results = []
    for city_code, city_name, ward_code, ward_name in DESIGNATED_CITY_PAIRS:
        result = {
            "city_code": city_code,
            "city_name": city_name,
            "city_count": fetch_count(city=city_code),
            "ward_code": ward_code,
            "ward_name": ward_name,
            "ward_count": fetch_count(city=ward_code),
        }
        logging.info("政令市の確認: %s", result)
        results.append(result)
    return results


def probe_adjacent_and_order() -> dict:
    first_code, second_code = ADJACENT_MUNICIPALITIES
    first_ids = fetch_ids(PAGE_SIZE, city=first_code)
    second_ids = fetch_ids(PAGE_SIZE, city=second_code)
    second_ids_again = fetch_ids(PAGE_SIZE, city=second_code)
    second_ids_small_pages = fetch_ids(SMALL_PAGE_SIZE, city=second_code)

    result = {
        "municipalities": {
            first_code: len(first_ids),
            second_code: len(second_ids),
        },
        "overlap_count": len(set(first_ids) & set(second_ids)),
        "order": {
            "municipality_code": second_code,
            "same_order_on_repeat": second_ids == second_ids_again,
            "same_order_with_small_pages": second_ids == second_ids_small_pages,
            "small_pages_distinct_count": len(set(second_ids_small_pages)),
            "small_pages_total_count": len(second_ids_small_pages),
            "sorted_by_shisetsu_id": second_ids == sorted(second_ids),
        },
    }
    logging.info("隣接市区町村と並び順の確認: %s", result)
    return result


def main() -> None:
    args = parse_args()
    started_at = datetime.now().astimezone()
    run_dir = INVESTIGATION_DATA_DIR / started_at.strftime("%Y%m%dT%H%M%S%z")
    run_dir.mkdir(parents=True, exist_ok=False)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.FileHandler(run_dir / "probe.log", encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )
    logging.info("確認開始: started_at=%s", started_at.isoformat())

    results: dict = {"started_at": started_at.isoformat()}
    if not args.skip_prefectures:
        results["prefecture_partition"] = probe_prefecture_partition()
    results["designated_cities"] = probe_designated_cities()
    results["adjacent_and_order"] = probe_adjacent_and_order()
    results["finished_at"] = datetime.now().astimezone().isoformat()

    output_path = run_dir / "probe_result.json"
    output_path.write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    logging.info("確認完了: output=%s", output_path)


if __name__ == "__main__":
    main()
