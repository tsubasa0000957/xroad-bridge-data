import argparse
import json
import logging
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd


EARTH_RADIUS_METERS = 6_371_008.8
# 近接ペアの探索に使う格子の大きさ（度）。約50m四方で、隣接セルまで調べる
GRID_SIZE_DEGREES = 0.0005
NEAR_PAIR_THRESHOLD_METERS = 30.0
# 日本の範囲外（0,0など）の座標は近接ペアの探索から除く
JAPAN_LATITUDE_RANGE = (20.0, 46.0)
JAPAN_LONGITUDE_RANGE = (122.0, 154.0)

SUMMARY_FILENAME = "gyousei_kuiki_summary.csv"
LOG_FILENAME = "gyousei_kuiki_analysis.log"
STRUCTURE_ISSUES_FILENAME = "gyousei_kuiki_structure_issues.csv"
MUNICIPALITIES_FILENAME = "gyousei_kuiki_municipalities.csv"
MANAGER_MISMATCHES_FILENAME = "gyousei_kuiki_manager_mismatches.csv"
MANAGER_CODE_VARIANTS_FILENAME = "kanrisya_code_variants.csv"
NEAR_PAIRS_FILENAME = "cross_municipality_near_pairs.csv"

# 東京都特別区の市区町村コード範囲（131016〜131237）
TOKYO_SPECIAL_WARD_RANGE = (131016, 131237)
MUNICIPAL_MANAGER_KUBUN = {"4", "5"}


def parse_args() -> Path:
    parser = argparse.ArgumentParser()
    parser.add_argument("target_dir", type=Path)

    args = parser.parse_args()
    target_dir: Path = args.target_dir

    if not target_dir.is_dir():
        parser.error("解析対象フォルダが存在しません")
    if not (target_dir / "all.jsonl").is_file():
        parser.error("all.jsonlが存在しません")
    return target_dir


def is_valid_municipality_code(code: Any) -> bool:
    if not isinstance(code, str) or len(code) != 6:
        return False
    if not code.isascii() or not code.isdigit():
        return False

    weighted_num = sum(int(code[i]) * (6 - i) for i in range(5))
    check_digit = (11 - (weighted_num % 11)) % 10
    return check_digit == int(code[5])


def to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def blank_to_none(value: Any) -> Any:
    # APIは値がない項目を空文字で返すことがあるため、欠損として扱う
    if isinstance(value, str) and value.strip() == "":
        return None
    return value


def extract_row(record: dict, record_number: int) -> dict:
    syogen = record.get("syogen") or {}
    gyousei_kuiki = syogen.get("gyousei_kuiki")
    kanrisya = syogen.get("kanrisya") or {}
    ichi = syogen.get("ichi") or {}
    shisetsu = syogen.get("shisetsu") or {}

    if gyousei_kuiki is None:
        structure = "missing"
        gyousei_kuiki_values: dict = {}
    elif isinstance(gyousei_kuiki, dict):
        structure = "object"
        gyousei_kuiki_values = gyousei_kuiki
    elif isinstance(gyousei_kuiki, list):
        structure = "list"
        gyousei_kuiki_values = {}
    else:
        structure = type(gyousei_kuiki).__name__
        gyousei_kuiki_values = {}

    return {
        "record_number": record_number,
        "shisetsu_id": record.get("shisetsu_id"),
        "facility_name": shisetsu.get("meisyou"),
        "kanrisya_code": record.get("kanrisya_code"),
        "manager_kubun": kanrisya.get("kubun"),
        "manager_name": kanrisya.get("meisyou"),
        "manager_office": kanrisya.get("jimusyo"),
        "structure": structure,
        "list_length": (
            len(gyousei_kuiki) if isinstance(gyousei_kuiki, list) else None
        ),
        "prefecture_code": blank_to_none(
            gyousei_kuiki_values.get("todoufuken_code")
        ),
        "prefecture_name": blank_to_none(
            gyousei_kuiki_values.get("todoufuken_mei")
        ),
        "municipality_code": blank_to_none(
            gyousei_kuiki_values.get("shikuchouson_code")
        ),
        "municipality_name": blank_to_none(
            gyousei_kuiki_values.get("shikuchouson_mei")
        ),
        "latitude": to_float(ichi.get("ido")),
        "longitude": to_float(ichi.get("keido")),
    }


def load_records(input_path: Path) -> pd.DataFrame:
    rows = []
    with input_path.open(encoding="utf-8") as input_file:
        for record_number, line in enumerate(input_file, start=1):
            if not line.strip():
                continue
            rows.append(extract_row(json.loads(line), record_number))
    return pd.DataFrame(rows)


def find_structure_issues(df: pd.DataFrame) -> pd.DataFrame:
    issues = []

    def add(mask: pd.Series, reason: str) -> None:
        part = df.loc[
            mask,
            [
                "record_number",
                "shisetsu_id",
                "facility_name",
                "prefecture_code",
                "municipality_code",
                "municipality_name",
            ],
        ].copy()
        part.insert(0, "reason", reason)
        issues.append(part)

    is_object = df["structure"] == "object"
    add(~is_object, "gyousei_kuikiがオブジェクトではない")
    add(
        is_object & df["prefecture_code"].isna(),
        "都道府県コードがない",
    )
    add(
        is_object & df["municipality_code"].isna(),
        "市区町村コードがない",
    )

    has_codes = (
        is_object
        & df["prefecture_code"].notna()
        & df["municipality_code"].notna()
    )
    prefix_mismatch = has_codes & (
        df["municipality_code"].astype(str).str[:2]
        != df["prefecture_code"].astype(str)
    )
    add(prefix_mismatch, "市区町村コードの先頭2桁が都道府県コードと異なる")

    invalid_check_digit = (
        is_object
        & df["municipality_code"].notna()
        & ~df["municipality_code"].map(is_valid_municipality_code)
    )
    add(invalid_check_digit, "市区町村コードの形式またはチェックディジットが不正")

    if not issues:
        return pd.DataFrame()
    return pd.concat(issues, ignore_index=True)


def summarize_municipalities(df: pd.DataFrame) -> pd.DataFrame:
    target = df[df["municipality_code"].notna()]
    grouped = target.groupby("municipality_code", dropna=False)
    municipalities = grouped.agg(
        prefecture_code=("prefecture_code", "first"),
        municipality_names=(
            "municipality_name",
            lambda names: "|".join(sorted({str(n) for n in names})),
        ),
        name_variant_count=("municipality_name", "nunique"),
        bridge_count=("shisetsu_id", "size"),
    ).reset_index()

    codes = pd.to_numeric(
        municipalities["municipality_code"], errors="coerce"
    )
    is_tokyo_special_ward = codes.between(*TOKYO_SPECIAL_WARD_RANGE)
    # 政令市の行政区はコードが政令市本体と異なり、名称が「区」で終わる
    is_designated_city_ward = (
        municipalities["municipality_names"].str.endswith("区")
        & ~is_tokyo_special_ward
    )
    municipalities["is_designated_city_ward"] = is_designated_city_ward
    return municipalities


def find_manager_mismatches(df: pd.DataFrame) -> pd.DataFrame:
    municipal = df[
        df["manager_kubun"].astype(str).isin(MUNICIPAL_MANAGER_KUBUN)
        & df["municipality_code"].notna()
    ]
    mismatches = municipal[
        municipal["kanrisya_code"].astype(str)
        != municipal["municipality_code"].astype(str)
    ]
    return mismatches[
        [
            "record_number",
            "shisetsu_id",
            "facility_name",
            "manager_kubun",
            "kanrisya_code",
            "manager_name",
            "prefecture_code",
            "municipality_code",
            "municipality_name",
        ]
    ]


def find_manager_code_variants(df: pd.DataFrame) -> pd.DataFrame:
    target = df[df["kanrisya_code"].notna()]
    combos = (
        target.groupby(
            ["kanrisya_code", "manager_kubun", "manager_name"], dropna=False
        )
        .size()
        .reset_index(name="bridge_count")
    )
    variant_counts = combos.groupby("kanrisya_code").size()
    multi_codes = variant_counts[variant_counts > 1].index
    return combos[combos["kanrisya_code"].isin(multi_codes)]


def haversine_meters(
        latitude_1: np.ndarray,
        longitude_1: np.ndarray,
        latitude_2: np.ndarray,
        longitude_2: np.ndarray,
    ) -> np.ndarray:
    lat1 = np.radians(latitude_1)
    lat2 = np.radians(latitude_2)
    dlat = lat2 - lat1
    dlon = np.radians(longitude_2 - longitude_1)
    a = (
        np.sin(dlat / 2) ** 2
        + np.cos(lat1) * np.cos(lat2) * np.sin(dlon / 2) ** 2
    )
    return 2 * EARTH_RADIUS_METERS * np.arcsin(np.sqrt(a))


def find_cross_municipality_near_pairs(
        df: pd.DataFrame,
        threshold_meters: float = NEAR_PAIR_THRESHOLD_METERS,
    ) -> pd.DataFrame:
    located = df[
        df["latitude"].between(*JAPAN_LATITUDE_RANGE)
        & df["longitude"].between(*JAPAN_LONGITUDE_RANGE)
        & df["municipality_code"].notna()
    ].copy()
    located["cell_lat"] = np.floor(
        located["latitude"] / GRID_SIZE_DEGREES
    ).astype(np.int64)
    located["cell_lon"] = np.floor(
        located["longitude"] / GRID_SIZE_DEGREES
    ).astype(np.int64)

    base = located[
        [
            "record_number",
            "shisetsu_id",
            "facility_name",
            "manager_name",
            "municipality_code",
            "municipality_name",
            "latitude",
            "longitude",
            "cell_lat",
            "cell_lon",
        ]
    ]

    candidates = []
    # 同じセルと8方向の隣接セルを比較する。重複を避けるため record_number の小さい側を左に置く
    for d_lat in (-1, 0, 1):
        for d_lon in (-1, 0, 1):
            shifted = base.copy()
            shifted["cell_lat"] = shifted["cell_lat"] + d_lat
            shifted["cell_lon"] = shifted["cell_lon"] + d_lon
            merged = base.merge(
                shifted,
                on=["cell_lat", "cell_lon"],
                suffixes=("_1", "_2"),
            )
            merged = merged[
                (merged["record_number_1"] < merged["record_number_2"])
                & (merged["municipality_code_1"] != merged["municipality_code_2"])
            ]
            if merged.empty:
                continue
            merged["distance_meters"] = haversine_meters(
                merged["latitude_1"].to_numpy(),
                merged["longitude_1"].to_numpy(),
                merged["latitude_2"].to_numpy(),
                merged["longitude_2"].to_numpy(),
            )
            candidates.append(
                merged[merged["distance_meters"] <= threshold_meters]
            )

    columns = [
        "record_number_1",
        "shisetsu_id_1",
        "facility_name_1",
        "manager_name_1",
        "municipality_code_1",
        "municipality_name_1",
        "record_number_2",
        "shisetsu_id_2",
        "facility_name_2",
        "manager_name_2",
        "municipality_code_2",
        "municipality_name_2",
        "distance_meters",
        "same_facility_name",
    ]
    if not candidates:
        return pd.DataFrame(columns=columns)

    pairs = pd.concat(candidates, ignore_index=True).drop_duplicates(
        subset=["record_number_1", "record_number_2"]
    )
    pairs["same_facility_name"] = (
        pairs["facility_name_1"] == pairs["facility_name_2"]
    )
    return pairs[columns].sort_values("distance_meters").reset_index(drop=True)


def build_summary(
        df: pd.DataFrame,
        structure_issues: pd.DataFrame,
        municipalities: pd.DataFrame,
        manager_mismatches: pd.DataFrame,
        manager_code_variants: pd.DataFrame,
        near_pairs: pd.DataFrame,
    ) -> pd.DataFrame:
    def issue_count(reason: str) -> int:
        if structure_issues.empty:
            return 0
        return int((structure_issues["reason"] == reason).sum())

    municipal_manager_count = int(
        df["manager_kubun"].astype(str).isin(MUNICIPAL_MANAGER_KUBUN).sum()
    )
    rows = [
        ("総レコード数", len(df)),
        ("gyousei_kuikiがオブジェクト", int((df["structure"] == "object").sum())),
        ("gyousei_kuikiが配列", int((df["structure"] == "list").sum())),
        ("gyousei_kuikiがない", int((df["structure"] == "missing").sum())),
        ("都道府県コードがない", issue_count("都道府県コードがない")),
        ("市区町村コードがない", issue_count("市区町村コードがない")),
        (
            "市区町村コードの先頭2桁が都道府県コードと異なる",
            issue_count("市区町村コードの先頭2桁が都道府県コードと異なる"),
        ),
        (
            "市区町村コードの形式またはチェックディジットが不正",
            issue_count("市区町村コードの形式またはチェックディジットが不正"),
        ),
        ("異なる市区町村コード", len(municipalities)),
        (
            "名称が複数ある市区町村コード",
            int((municipalities["name_variant_count"] > 1).sum()),
        ),
        (
            "政令市の行政区コード",
            int(municipalities["is_designated_city_ward"].sum()),
        ),
        ("管理者区分が政令市・市区町村のレコード", municipal_manager_count),
        ("うち管理者コードと市区町村コードが異なる", len(manager_mismatches)),
        (
            "管理者コードに区分・名称の組が複数ある管理者コード",
            int(manager_code_variants["kanrisya_code"].nunique())
            if not manager_code_variants.empty
            else 0,
        ),
        (
            f"市区町村が異なり{NEAR_PAIR_THRESHOLD_METERS:g}m以内にある組",
            len(near_pairs),
        ),
        (
            "うち施設名が同じ組",
            int(near_pairs["same_facility_name"].sum()) if len(near_pairs) else 0,
        ),
    ]
    return pd.DataFrame(rows, columns=["item", "value"])


def main() -> None:
    target_dir = parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.FileHandler(target_dir / LOG_FILENAME, encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )

    input_path = target_dir / "all.jsonl"
    logging.info("解析開始: input=%s", input_path)
    df = load_records(input_path)
    logging.info("読み込み完了: records=%d", len(df))

    structure_issues = find_structure_issues(df)
    municipalities = summarize_municipalities(df)
    manager_mismatches = find_manager_mismatches(df)
    manager_code_variants = find_manager_code_variants(df)
    near_pairs = find_cross_municipality_near_pairs(df)
    summary = build_summary(
        df,
        structure_issues,
        municipalities,
        manager_mismatches,
        manager_code_variants,
        near_pairs,
    )

    outputs = {
        SUMMARY_FILENAME: summary,
        STRUCTURE_ISSUES_FILENAME: structure_issues,
        MUNICIPALITIES_FILENAME: municipalities,
        MANAGER_MISMATCHES_FILENAME: manager_mismatches,
        MANAGER_CODE_VARIANTS_FILENAME: manager_code_variants,
        NEAR_PAIRS_FILENAME: near_pairs,
    }
    for filename, frame in outputs.items():
        frame.to_csv(target_dir / filename, index=False, encoding="utf-8")

    for item, value in summary.itertuples(index=False):
        logging.info("%s: %s", item, value)
    logging.info("解析完了: output_dir=%s", target_dir)


if __name__ == "__main__":
    main()
