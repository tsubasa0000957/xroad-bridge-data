import argparse
import logging
from collections import Counter
from pathlib import Path
from typing import Any, cast

import numpy as np
import pandas as pd


CHUNK_SIZE = 5000
EARTH_RADIUS_METERS = 6_371_008.8
SHISETSU_ID_COORDINATE_PATTERN = (
    r"^(?P<latitude>[+-]?\d+(?:\.(?P<latitude_fraction>\d+))?),"
    r"(?P<longitude>[+-]?\d+(?:\.(?P<longitude_fraction>\d+))?)$"
)

ANALYSIS_SUMMARY_FILENAME = "analysis_summary.csv"
ANALYSIS_LOG_FILENAME = "analysis.log"
DUPLICATE_IDS_FILENAME = "duplicate_shisetsu_ids.csv"
DUPLICATE_INSPECTION_RECORDS_FILENAME = (
    "duplicate_shisetsu_id_nendo_records.csv"
)
FORMAT_SUMMARY_FILENAME = "shisetsu_id_format_summary.csv"
INVALID_IDS_FILENAME = "invalid_shisetsu_ids.csv"
POSITION_MISMATCHES_FILENAME = "shisetsu_id_position_mismatches.csv"
POSITION_DISTANCE_DISTRIBUTION_FILENAME = (
    "shisetsu_id_position_distance_distribution.csv"
)

INVALID_ID_COLUMNS = [
    "source",
    "record_number",
    "reason",
    "shisetsu_id",
    "facility_name",
]
POSITION_MISMATCH_COLUMNS = [
    "source",
    "record_number",
    "shisetsu_id",
    "facility_name",
    "manager_name",
    "prefecture_name",
    "municipality_name",
    "id_latitude",
    "id_longitude",
    "current_latitude",
    "current_longitude",
    "latitude_difference_degrees",
    "longitude_difference_degrees",
    "distance_meters",
]
DISTANCE_BUCKETS = [
    ("0m以上1m未満", 0.0, 1.0),
    ("1m以上10m未満", 1.0, 10.0),
    ("10m以上100m未満", 10.0, 100.0),
    ("100m以上1km未満", 100.0, 1_000.0),
    ("1km以上10km未満", 1_000.0, 10_000.0),
    ("10km以上", 10_000.0, None),
]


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


def calculate_distances_meters(
        id_latitudes: pd.Series,
        id_longitudes: pd.Series,
        current_latitudes: pd.Series,
        current_longitudes: pd.Series,
) -> np.ndarray:
    id_latitude_radians = np.radians(id_latitudes.to_numpy(dtype=float))
    id_longitude_radians = np.radians(id_longitudes.to_numpy(dtype=float))
    current_latitude_radians = np.radians(
        current_latitudes.to_numpy(dtype=float)
    )
    current_longitude_radians = np.radians(
        current_longitudes.to_numpy(dtype=float)
    )

    latitude_difference = current_latitude_radians - id_latitude_radians
    longitude_difference = current_longitude_radians - id_longitude_radians

    haversine_value = (
        np.sin(latitude_difference / 2) ** 2
        + np.cos(id_latitude_radians)
        * np.cos(current_latitude_radians)
        * np.sin(longitude_difference / 2) ** 2
    )
    haversine_value = np.clip(haversine_value, 0.0, 1.0)

    return (
        2
        * EARTH_RADIUS_METERS
        * np.arcsin(np.sqrt(haversine_value))
    )


def analyze_input_file(
        endpoint_name: str,
        input_file: Path,
        output_dir: Path,
) -> dict[str, object]:
    duplicate_records_output_path = (
        output_dir / DUPLICATE_INSPECTION_RECORDS_FILENAME
    )
    duplicate_ids_output_path = output_dir / DUPLICATE_IDS_FILENAME
    format_summary_output_path = output_dir / FORMAT_SUMMARY_FILENAME
    invalid_ids_output_path = output_dir / INVALID_IDS_FILENAME
    position_mismatches_output_path = output_dir / POSITION_MISMATCHES_FILENAME
    position_distance_distribution_output_path = (
        output_dir / POSITION_DISTANCE_DISTRIBUTION_FILENAME
    )

    chunks = pd.read_json(
        input_file,
        lines=True,
        chunksize=CHUNK_SIZE,
    )

    total_records = 0
    null_id_count = 0
    empty_id_count = 0
    coordinate_format_id_count = 0
    non_coordinate_format_id_count = 0
    missing_current_position_count = 0
    invalid_current_position_count = 0
    position_comparable_count = 0
    position_match_count = 0
    position_mismatch_count = 0

    id_counts: Counter[str] = Counter()
    inspection_key_counts: Counter[tuple[object, object]] = Counter()
    coordinate_precision_counts: Counter[tuple[int, int]] = Counter()
    mismatch_distances: list[float] = []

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

        shisetsu_id_strings = shisetsu_ids.astype("string")
        coordinate_parts = shisetsu_id_strings.str.extract(
            SHISETSU_ID_COORDINATE_PATTERN
        )
        id_latitudes = pd.to_numeric(
            coordinate_parts["latitude"],
            errors="coerce",
        )
        id_longitudes = pd.to_numeric(
            coordinate_parts["longitude"],
            errors="coerce",
        )

        coordinate_syntax_mask = (
            coordinate_parts["latitude"].notna()
            & coordinate_parts["longitude"].notna()
        )
        coordinate_range_mask = (
            id_latitudes.between(-90, 90)
            & id_longitudes.between(-180, 180)
        )
        coordinate_format_mask = (
            coordinate_syntax_mask
            & coordinate_range_mask
        )
        non_coordinate_format_mask = (
            ~invalid_mask
            & ~coordinate_format_mask
        )

        coordinate_format_id_count += int(coordinate_format_mask.sum())
        non_coordinate_format_id_count += int(
            non_coordinate_format_mask.sum()
        )

        latitude_decimal_places = (
            coordinate_parts["latitude_fraction"]
            .fillna("")
            .str.len()
        )
        longitude_decimal_places = (
            coordinate_parts["longitude_fraction"]
            .fillna("")
            .str.len()
        )
        coordinate_precision_counts.update(
            (
                int(latitude_places),
                int(longitude_places),
            )
            for latitude_places, longitude_places in zip(
                latitude_decimal_places[coordinate_format_mask],
                longitude_decimal_places[coordinate_format_mask],
            )
        )

        record_numbers = pd.Series(
            range(
                total_records - len(chunk) + 1,
                total_records + 1,
            ),
            index=chunk.index,
        )
        facility_names = (
            chunk["syogen"]
            .str.get("shisetsu")
            .str.get("meisyou")
        )

        invalid_reasons = pd.Series(
            pd.NA,
            index=chunk.index,
            dtype="string",
        )
        invalid_reasons.loc[null_mask] = "null"
        invalid_reasons.loc[empty_mask] = "empty"
        invalid_reasons.loc[non_coordinate_format_mask] = (
            "non_coordinate_format"
        )
        invalid_id_mask = invalid_reasons.notna()

        if invalid_id_mask.any():
            invalid_id_records = pd.DataFrame(
                {
                    "source": endpoint_name,
                    "record_number": record_numbers[invalid_id_mask],
                    "reason": invalid_reasons[invalid_id_mask],
                    "shisetsu_id": shisetsu_ids[invalid_id_mask],
                    "facility_name": facility_names[invalid_id_mask],
                }
            )
            invalid_id_records.to_csv(
                invalid_ids_output_path,
                mode="a",
                header=False,
                index=False,
                encoding="utf-8",
            )

        current_positions = chunk["syogen"].str.get("ichi")
        current_latitudes = pd.to_numeric(
            current_positions.str.get("ido"),
            errors="coerce",
        )
        current_longitudes = pd.to_numeric(
            current_positions.str.get("keido"),
            errors="coerce",
        )
        current_position_present_mask = (
            current_latitudes.notna()
            & current_longitudes.notna()
        )
        current_position_range_mask = (
            current_latitudes.between(-90, 90)
            & current_longitudes.between(-180, 180)
        )
        current_position_valid_mask = (
            current_position_present_mask
            & current_position_range_mask
        )
        comparable_position_mask = (
            coordinate_format_mask
            & current_position_valid_mask
        )

        missing_current_position_count += int(
            (
                coordinate_format_mask
                & ~current_position_present_mask
            ).sum()
        )
        invalid_current_position_count += int(
            (
                coordinate_format_mask
                & current_position_present_mask
                & ~current_position_range_mask
            ).sum()
        )
        position_comparable_count += int(comparable_position_mask.sum())

        latitude_tolerances = (
            0.5
            * 10.0 ** -latitude_decimal_places.astype(float)
        )
        longitude_tolerances = (
            0.5
            * 10.0 ** -longitude_decimal_places.astype(float)
        )
        latitude_differences = current_latitudes - id_latitudes
        longitude_differences = current_longitudes - id_longitudes

        position_match_mask = (
            comparable_position_mask
            & latitude_differences.abs().le(latitude_tolerances)
            & longitude_differences.abs().le(longitude_tolerances)
        )
        position_mismatch_mask = (
            comparable_position_mask
            & ~position_match_mask
        )

        position_match_count += int(position_match_mask.sum())
        position_mismatch_count += int(position_mismatch_mask.sum())

        if position_mismatch_mask.any():
            mismatch_indices = position_mismatch_mask[
                position_mismatch_mask
            ].index
            distances = calculate_distances_meters(
                id_latitudes.loc[mismatch_indices],
                id_longitudes.loc[mismatch_indices],
                current_latitudes.loc[mismatch_indices],
                current_longitudes.loc[mismatch_indices],
            )
            mismatch_distances.extend(distances.tolist())

            manager_names = (
                chunk["syogen"]
                .str.get("kanrisya")
                .str.get("meisyou")
            )
            administrative_areas = (
                chunk["syogen"]
                .str.get("gyousei_kuiki")
            )

            mismatch_records = pd.DataFrame(index=mismatch_indices)
            mismatch_records["source"] = endpoint_name
            mismatch_records["record_number"] = record_numbers
            mismatch_records["shisetsu_id"] = shisetsu_ids
            mismatch_records["facility_name"] = facility_names
            mismatch_records["manager_name"] = manager_names
            mismatch_records["prefecture_name"] = (
                administrative_areas.str.get("todoufuken_mei")
            )
            mismatch_records["municipality_name"] = (
                administrative_areas.str.get("shikuchouson_mei")
            )
            mismatch_records["id_latitude"] = id_latitudes
            mismatch_records["id_longitude"] = id_longitudes
            mismatch_records["current_latitude"] = current_latitudes
            mismatch_records["current_longitude"] = current_longitudes
            mismatch_records["latitude_difference_degrees"] = (
                latitude_differences
            )
            mismatch_records["longitude_difference_degrees"] = (
                longitude_differences
            )
            mismatch_records["distance_meters"] = distances
            mismatch_records = mismatch_records[
                POSITION_MISMATCH_COLUMNS
            ]

            mismatch_records.to_csv(
                position_mismatches_output_path,
                mode="a",
                header=False,
                index=False,
                encoding="utf-8",
            )

    if (
        null_id_count
        + empty_id_count
        + coordinate_format_id_count
        + non_coordinate_format_id_count
        != total_records
    ):
        raise RuntimeError(
            f"[{endpoint_name}] ID形式の集計件数が総件数と一致しません"
        )

    if (
        missing_current_position_count
        + invalid_current_position_count
        + position_comparable_count
        != coordinate_format_id_count
    ):
        raise RuntimeError(
            f"[{endpoint_name}] 位置比較の集計件数が座標形式ID件数と一致しません"
        )

    if (
        position_match_count
        + position_mismatch_count
        != position_comparable_count
    ):
        raise RuntimeError(
            f"[{endpoint_name}] 位置の一致・不一致件数が比較対象件数と一致しません"
        )

    format_summary_rows = [
        {
            "source": endpoint_name,
            "format_type": "coordinate",
            "latitude_decimal_places": latitude_places,
            "longitude_decimal_places": longitude_places,
            "record_count": count,
        }
        for (latitude_places, longitude_places), count
        in sorted(coordinate_precision_counts.items())
    ]
    format_summary_rows.extend(
        [
            {
                "source": endpoint_name,
                "format_type": "null",
                "latitude_decimal_places": None,
                "longitude_decimal_places": None,
                "record_count": null_id_count,
            },
            {
                "source": endpoint_name,
                "format_type": "empty",
                "latitude_decimal_places": None,
                "longitude_decimal_places": None,
                "record_count": empty_id_count,
            },
            {
                "source": endpoint_name,
                "format_type": "non_coordinate",
                "latitude_decimal_places": None,
                "longitude_decimal_places": None,
                "record_count": non_coordinate_format_id_count,
            },
        ]
    )
    format_summary_dataframe = pd.DataFrame(format_summary_rows)
    format_summary_dataframe["latitude_decimal_places"] = (
        format_summary_dataframe["latitude_decimal_places"].astype("Int64")
    )
    format_summary_dataframe["longitude_decimal_places"] = (
        format_summary_dataframe["longitude_decimal_places"].astype("Int64")
    )
    format_summary_dataframe.to_csv(
        format_summary_output_path,
        mode="a",
        header=not format_summary_output_path.exists(),
        index=False,
        encoding="utf-8",
    )

    distance_values = np.asarray(mismatch_distances, dtype=float)
    if len(distance_values) == 0:
        mismatch_min_distance_meters = None
        mismatch_median_distance_meters = None
        mismatch_p95_distance_meters = None
        mismatch_p99_distance_meters = None
        mismatch_max_distance_meters = None
    else:
        mismatch_min_distance_meters = float(np.min(distance_values))
        mismatch_median_distance_meters = float(np.median(distance_values))
        mismatch_p95_distance_meters = float(
            np.percentile(distance_values, 95)
        )
        mismatch_p99_distance_meters = float(
            np.percentile(distance_values, 99)
        )
        mismatch_max_distance_meters = float(np.max(distance_values))

    distance_distribution_rows = []
    for label, lower_bound, upper_bound in DISTANCE_BUCKETS:
        distance_mask = distance_values >= lower_bound
        if upper_bound is not None:
            distance_mask &= distance_values < upper_bound

        bucket_count = int(distance_mask.sum())
        if position_mismatch_count == 0:
            bucket_percentage = 0.0
        else:
            bucket_percentage = (
                bucket_count
                / position_mismatch_count
                * 100
            )

        distance_distribution_rows.append(
            {
                "source": endpoint_name,
                "distance_range": label,
                "lower_bound_meters": lower_bound,
                "upper_bound_meters": upper_bound,
                "record_count": bucket_count,
                "percentage": bucket_percentage,
            }
        )

    pd.DataFrame(distance_distribution_rows).to_csv(
        position_distance_distribution_output_path,
        mode="a",
        header=not position_distance_distribution_output_path.exists(),
        index=False,
        encoding="utf-8",
    )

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
            chunksize=CHUNK_SIZE,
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
    logging.info(
        "[%s] ID形式・位置比較: coordinate_format_id_count=%d, "
        "non_coordinate_format_id_count=%d, "
        "missing_current_position_count=%d, "
        "invalid_current_position_count=%d, "
        "position_comparable_count=%d, position_match_count=%d, "
        "position_mismatch_count=%d, mismatch_min_distance_meters=%s, "
        "mismatch_median_distance_meters=%s, "
        "mismatch_p95_distance_meters=%s, "
        "mismatch_p99_distance_meters=%s, "
        "mismatch_max_distance_meters=%s",
        endpoint_name,
        coordinate_format_id_count,
        non_coordinate_format_id_count,
        missing_current_position_count,
        invalid_current_position_count,
        position_comparable_count,
        position_match_count,
        position_mismatch_count,
        mismatch_min_distance_meters,
        mismatch_median_distance_meters,
        mismatch_p95_distance_meters,
        mismatch_p99_distance_meters,
        mismatch_max_distance_meters,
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
        "coordinate_format_id_count": coordinate_format_id_count,
        "non_coordinate_format_id_count": non_coordinate_format_id_count,
        "missing_current_position_count": missing_current_position_count,
        "invalid_current_position_count": invalid_current_position_count,
        "position_comparable_count": position_comparable_count,
        "position_match_count": position_match_count,
        "position_mismatch_count": position_mismatch_count,
        "mismatch_min_distance_meters": mismatch_min_distance_meters,
        "mismatch_median_distance_meters": mismatch_median_distance_meters,
        "mismatch_p95_distance_meters": mismatch_p95_distance_meters,
        "mismatch_p99_distance_meters": mismatch_p99_distance_meters,
        "mismatch_max_distance_meters": mismatch_max_distance_meters,
    }

    return summary


def main() -> None:
    target_dir = parse_args()

    log_path = target_dir / ANALYSIS_LOG_FILENAME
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

    summary_output_path = target_dir / ANALYSIS_SUMMARY_FILENAME
    duplicate_records_output_path = (
        target_dir / DUPLICATE_INSPECTION_RECORDS_FILENAME
    )
    duplicate_ids_output_path = target_dir / DUPLICATE_IDS_FILENAME
    format_summary_output_path = target_dir / FORMAT_SUMMARY_FILENAME
    invalid_ids_output_path = target_dir / INVALID_IDS_FILENAME
    position_mismatches_output_path = target_dir / POSITION_MISMATCHES_FILENAME
    position_distance_distribution_output_path = (
        target_dir / POSITION_DISTANCE_DISTRIBUTION_FILENAME
    )

    output_paths = [
        summary_output_path,
        duplicate_records_output_path,
        duplicate_ids_output_path,
        format_summary_output_path,
        invalid_ids_output_path,
        position_mismatches_output_path,
        position_distance_distribution_output_path,
    ]
    for output_path in output_paths:
        output_path.unlink(missing_ok=True)

    pd.DataFrame(columns=INVALID_ID_COLUMNS).to_csv(
        invalid_ids_output_path,
        index=False,
        encoding="utf-8",
    )
    pd.DataFrame(columns=POSITION_MISMATCH_COLUMNS).to_csv(
        position_mismatches_output_path,
        index=False,
        encoding="utf-8",
    )

    summary_rows: list[dict[str, object]] = []

    for endpoint_name, input_file in target_files.items():
        # 戻り値の辞書を受け取る
        summary_row = analyze_input_file(
            endpoint_name,
            input_file,
            target_dir,
        )

        # リストへ1行分を追加する
        summary_rows.append(summary_row)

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
        "duplicate_inspection_records=%s, format_summary=%s, "
        "invalid_ids=%s, position_mismatches=%s, "
        "position_distance_distribution=%s",
        target_dir,
        summary_output_path,
        duplicate_ids_output_path,
        duplicate_records_output,
        format_summary_output_path,
        invalid_ids_output_path,
        position_mismatches_output_path,
        position_distance_distribution_output_path,
    )


if __name__ == "__main__":
    try:
        main()
    except Exception:
        logging.exception("解析処理が異常終了しました")
        raise
