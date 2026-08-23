import argparse
import logging
from collections import Counter
from pathlib import Path
from typing import Any, cast

import pandas as pd


def parse_args() -> Path:
    parser = argparse.ArgumentParser()
    parser.add_argument("target_dir", type=Path)

    args = parser.parse_args()
    target_dir: Path = args.target_dir

    if not args.target_dir.is_dir():
        parser.error("解析対象フォルダが存在しません")
    return target_dir


def resolve_input_files(target_dir: Path) -> dict[str, Path]:
    target_files = {
        "all": target_dir / "all.jsonl",
        "lastest": target_dir / "lastest.jsonl",
    }

    for endpoint_name, input_file in target_files.items():
        if not input_file.is_file():
            raise FileNotFoundError(
                f"処理対象ファイルがありません: "
                f"endpoint: {endpoint_name}, input_file: {input_file}"
            )

    return target_files


def analyze_input_file(
        endpoint_name: str,
        input_file: Path,
        duplicate_records_output_path: Path,
        duplicate_ids_output_path: Path,
) -> dict[str, object]:
    chunks = pd.read_json(
        input_file,
        lines=True,
        chunksize=5000,
    )

    total_records = 0
    null_id_count = 0
    empty_id_count = 0

    id_counts: Counter[str] = Counter()
    inspection_key_counts: Counter[tuple[object, object]] = Counter()

    for chunk in chunks:
        shisetsu_ids = chunk["shisetsu_id"]
        inspection_years = chunk["tenken"].str.get("nendo")

        total_records += len(chunk)

        null_mask: pd.Series = shisetsu_ids.isna()
        empty_mask: pd.Series = shisetsu_ids.eq("")
        # 無効データのマスク: null or "" -> True
        invalid_mask = null_mask | empty_mask

        null_id_count += null_mask.sum()
        empty_id_count += empty_mask.sum()

        # not(invalid_mask)をseriesに適用
        valid_ids = shisetsu_ids[~invalid_mask]
        id_counts.update(valid_ids)

        inspection_keys = zip(
            valid_ids,
            inspection_years[~invalid_mask],
        )

        inspection_key_counts.update(inspection_keys)

    distinct_id_count = len(id_counts)

    valid_id_count = (
        total_records
        - null_id_count
        - empty_id_count
    )

    duplicate_count = valid_id_count - distinct_id_count

    duplicate_id_counts: dict[str, int] = {
        shisetsu_id: count
        for shisetsu_id, count in id_counts.items()
        if count > 1
    }

    duplicate_ids_dataframe = pd.DataFrame(
        duplicate_id_counts.items(),
        columns=["shisetsu_id", "record_count"],
    )

    duplicate_ids_dataframe.insert(
        0,
        "source",
        endpoint_name,
    )

    duplicate_ids_dataframe.to_csv(
        duplicate_ids_output_path,
        mode="a",
        header=not duplicate_ids_output_path.exists(),
        index=False,
        encoding="utf-8",
    )

    duplicate_inspection_key_counts = {
        inspection_key: count
        for inspection_key, count
        in inspection_key_counts.items()
        if count > 1
    }

    duplicate_inspection_record_count = 0

    if len(duplicate_inspection_key_counts) != 0:
        duplicate_chunks = pd.read_json(
            input_file,
            lines=True,
            chunksize=5000,
        )

        for chunk in duplicate_chunks:
            shisetsu_ids = chunk["shisetsu_id"]
            inspection_years = chunk["tenken"].str.get("nendo")

            inspection_keys = zip(
                shisetsu_ids,
                inspection_years,
            )

            duplicate_key_mask = []

            for inspection_key in inspection_keys:
                is_duplicate = (
                    inspection_key in duplicate_inspection_key_counts
                )
                duplicate_key_mask.append(is_duplicate)

            duplicate_records = chunk[duplicate_key_mask]

            if duplicate_records.empty:
                continue

            duplicate_records.insert(
                0,
                "source",
                endpoint_name,
            )

            duplicate_inspection_record_count += len(duplicate_records)

            duplicate_record_dicts = cast(
                list[dict[str, Any]],
                duplicate_records.to_dict(orient="records"),
            )

            normalized_duplicate_records = pd.json_normalize(
                duplicate_record_dicts,
            )

            normalized_duplicate_records.to_csv(
                duplicate_records_output_path,
                mode="a",
                header=not duplicate_records_output_path.exists(),
                index=False,
                encoding="utf-8",
            )

    logging.info(
        "[%s] 解析完了: total_records=%d, null_id_count=%d, "
        "empty_id_count=%d, valid_id_count=%d, distinct_id_count=%d, "
        "duplicate_id_group_count=%d, duplicate_count=%d, "
        "distinct_inspection_key_count=%d, "
        "duplicate_inspection_key_group_count=%d, "
        "duplicate_inspection_record_count=%d",
        endpoint_name,
        total_records,
        null_id_count,
        empty_id_count,
        valid_id_count,
        distinct_id_count,
        len(duplicate_id_counts),
        duplicate_count,
        len(inspection_key_counts),
        len(duplicate_inspection_key_counts),
        duplicate_inspection_record_count,
    )

    summary: dict[str, object] = {
        "source": endpoint_name,
        "total_records": total_records,
        "null_id_count": null_id_count,
        "empty_id_count": empty_id_count,
        "valid_id_count": valid_id_count,
        "distinct_id_count": distinct_id_count,
        "duplicate_id_group_count": len(duplicate_id_counts),
        "duplicate_count": duplicate_count,
        "distinct_inspection_key_count": len(
            inspection_key_counts
        ),
        "duplicate_inspection_key_group_count": len(
            duplicate_inspection_key_counts
        ),
        "duplicate_inspection_record_count": (
            duplicate_inspection_record_count
        ),
    }

    return summary


def main() -> None:
    target_dir = parse_args()

    log_path = target_dir / "analysis.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.FileHandler(log_path, mode="w", encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )

    logging.info("解析開始: input_dir=%s", target_dir)

    target_files = resolve_input_files(target_dir)

    duplicate_records_output_path = (
        target_dir
        / "duplicate_shisetsu_id_nendo_records.csv"
    )

    duplicate_ids_output_path = (
        target_dir
        / "duplicate_shisetsu_ids.csv"
    )

    duplicate_records_output_path.unlink(
        missing_ok=True
    )

    duplicate_ids_output_path.unlink(
        missing_ok=True
    )

    summary_rows: list[dict[str, object]] = []

    for endpoint_name, input_file in target_files.items():
        # 戻り値の辞書を受け取る
        summary_row = analyze_input_file(
            endpoint_name,
            input_file,
            duplicate_records_output_path,
            duplicate_ids_output_path,
        )

        # リストへ1行分を追加する
        summary_rows.append(summary_row)

    summary_output_path = (
        target_dir
        / "analysis_summary.csv"
    )

    summary_dataframe = pd.DataFrame(summary_rows)

    summary_dataframe.to_csv(
        summary_output_path,
        mode="w",
        index=False,
        encoding="utf-8",
    )

    duplicate_records_output = (
        duplicate_records_output_path
        if duplicate_records_output_path.exists()
        else "未作成（該当レコードなし）"
    )

    logging.info(
        "解析完了: input_dir=%s, summary=%s, duplicate_ids=%s, "
        "duplicate_inspection_records=%s",
        target_dir,
        summary_output_path,
        duplicate_ids_output_path,
        duplicate_records_output,
    )


if __name__ == "__main__":
    try:
        main()
    except Exception:
        logging.exception("解析処理が異常終了しました")
        raise
