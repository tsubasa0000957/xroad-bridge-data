import csv
import json
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = (
    REPOSITORY_ROOT
    / "scripts/investigations/analyze_shisetsu_id.py"
)


def make_record(
        shisetsu_id: str | None,
        latitude: float | None,
        longitude: float | None,
        record_number: int,
) -> dict:
    return {
        "shisetsu_id": shisetsu_id,
        "shisetsu_kubun": 1,
        "koushin_nichiji": "2026-01-01T00:00:00+09:00",
        "kanrisya_code": "000000",
        "syogen": {
            "shisetsu": {"meisyou": f"テスト橋{record_number}"},
            "kanrisya": {"meisyou": "テスト管理者"},
            "gyousei_kuiki": {
                "todoufuken_mei": "テスト県",
                "shikuchouson_mei": "テスト市",
            },
            "ichi": {
                "ido": latitude,
                "keido": longitude,
            },
        },
        "tenken": {"nendo": 2020 + record_number},
    }


class AnalyzeShisetsuIdTest(unittest.TestCase):
    def test_analyzes_id_formats_and_position_relationships(self):
        records = [
            make_record("35.00000,139.00000", 35.0, 139.0, 1),
            make_record("36.1,140.12", 36.14, 140.124, 2),
            make_record("not-coordinate", 35.0, 139.0, 3),
            make_record("", 35.0, 139.0, 4),
            make_record(None, 35.0, 139.0, 5),
            make_record("91.0,139.0", 91.0, 139.0, 6),
            make_record("37.00000,141.00000", None, 141.0, 7),
            make_record("38.00000,142.00000", 95.0, 142.0, 8),
            make_record("39.00000,143.00000", 39.1, 143.0, 9),
        ]

        with tempfile.TemporaryDirectory() as temporary_directory:
            target_dir = Path(temporary_directory)
            for endpoint_name in ("all", "lastest"):
                input_path = target_dir / f"{endpoint_name}.jsonl"
                with input_path.open("w", encoding="utf-8") as output_file:
                    for record in records:
                        json.dump(record, output_file, ensure_ascii=False)
                        output_file.write("\n")

            subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(SCRIPT_PATH),
                    str(target_dir),
                ],
                cwd=REPOSITORY_ROOT,
                check=True,
                capture_output=True,
                text=True,
            )

            with (target_dir / "analysis_summary.csv").open(
                encoding="utf-8",
                newline="",
            ) as input_file:
                summary_rows = list(csv.DictReader(input_file))

            self.assertEqual(len(summary_rows), 2)
            for summary in summary_rows:
                self.assertEqual(int(summary["total_records"]), 9)
                self.assertEqual(int(summary["null_id_count"]), 1)
                self.assertEqual(int(summary["empty_id_count"]), 1)
                self.assertEqual(
                    int(summary["coordinate_format_id_count"]),
                    5,
                )
                self.assertEqual(
                    int(summary["non_coordinate_format_id_count"]),
                    2,
                )
                self.assertEqual(
                    int(summary["missing_current_position_count"]),
                    1,
                )
                self.assertEqual(
                    int(summary["invalid_current_position_count"]),
                    1,
                )
                self.assertEqual(
                    int(summary["position_comparable_count"]),
                    3,
                )
                self.assertEqual(int(summary["position_match_count"]), 2)
                self.assertEqual(
                    int(summary["position_mismatch_count"]),
                    1,
                )

            with (target_dir / "shisetsu_id_format_summary.csv").open(
                encoding="utf-8",
                newline="",
            ) as input_file:
                format_rows = list(csv.DictReader(input_file))

            coordinate_formats = {
                (
                    row["source"],
                    row["latitude_decimal_places"],
                    row["longitude_decimal_places"],
                ): int(row["record_count"])
                for row in format_rows
                if row["format_type"] == "coordinate"
            }
            self.assertEqual(
                coordinate_formats,
                {
                    ("all", "1", "2"): 1,
                    ("all", "5", "5"): 4,
                    ("lastest", "1", "2"): 1,
                    ("lastest", "5", "5"): 4,
                },
            )

            with (target_dir / "invalid_shisetsu_ids.csv").open(
                encoding="utf-8",
                newline="",
            ) as input_file:
                invalid_rows = list(csv.DictReader(input_file))

            invalid_reasons = Counter(
                (row["source"], row["reason"])
                for row in invalid_rows
            )
            self.assertEqual(
                invalid_reasons,
                Counter(
                    {
                        ("all", "null"): 1,
                        ("all", "empty"): 1,
                        ("all", "non_coordinate_format"): 2,
                        ("lastest", "null"): 1,
                        ("lastest", "empty"): 1,
                        ("lastest", "non_coordinate_format"): 2,
                    }
                ),
            )

            with (target_dir / "shisetsu_id_position_mismatches.csv").open(
                encoding="utf-8",
                newline="",
            ) as input_file:
                mismatch_rows = list(csv.DictReader(input_file))

            self.assertEqual(len(mismatch_rows), 2)
            self.assertEqual(
                {row["shisetsu_id"] for row in mismatch_rows},
                {"39.00000,143.00000"},
            )
            self.assertTrue(
                all(
                    float(row["distance_meters"]) > 10_000
                    for row in mismatch_rows
                )
            )

            with (target_dir / "analysis.log").open(
                encoding="utf-8",
            ) as input_file:
                analysis_log = input_file.read()

            self.assertIn("position_mismatch_count=1", analysis_log)

    def test_extracts_duplicate_ids_and_inspection_keys(self):
        duplicate_id = "35.00000,139.00000"
        records = [
            make_record(duplicate_id, 35.0, 139.0, 1),
            make_record(duplicate_id, 35.0, 139.0, 2),
            make_record(duplicate_id, 35.0, 139.0, 3),
            make_record("36.00000,140.00000", 36.0, 140.0, 4),
        ]
        records[1]["tenken"]["nendo"] = records[0]["tenken"]["nendo"]

        with tempfile.TemporaryDirectory() as temporary_directory:
            target_dir = Path(temporary_directory)
            for endpoint_name in ("all", "lastest"):
                input_path = target_dir / f"{endpoint_name}.jsonl"
                with input_path.open("w", encoding="utf-8") as output_file:
                    for record in records:
                        json.dump(record, output_file, ensure_ascii=False)
                        output_file.write("\n")

            subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(SCRIPT_PATH),
                    str(target_dir),
                ],
                cwd=REPOSITORY_ROOT,
                check=True,
                capture_output=True,
                text=True,
            )

            with (target_dir / "analysis_summary.csv").open(
                encoding="utf-8",
                newline="",
            ) as input_file:
                summary_rows = list(csv.DictReader(input_file))

            self.assertEqual(len(summary_rows), 2)
            for summary in summary_rows:
                self.assertEqual(int(summary["total_records"]), 4)
                self.assertEqual(int(summary["distinct_id_count"]), 2)
                self.assertEqual(
                    int(summary["duplicate_id_group_count"]),
                    1,
                )
                self.assertEqual(int(summary["duplicate_count"]), 2)
                self.assertEqual(
                    int(summary["distinct_inspection_key_count"]),
                    3,
                )
                self.assertEqual(
                    int(summary["duplicate_inspection_key_group_count"]),
                    1,
                )
                self.assertEqual(
                    int(summary["duplicate_inspection_record_count"]),
                    2,
                )

            with (target_dir / "duplicate_shisetsu_ids.csv").open(
                encoding="utf-8",
                newline="",
            ) as input_file:
                duplicate_id_rows = list(csv.DictReader(input_file))

            self.assertEqual(len(duplicate_id_rows), 2)
            self.assertEqual(
                {row["source"] for row in duplicate_id_rows},
                {"all", "lastest"},
            )
            self.assertTrue(
                all(
                    row["shisetsu_id"] == duplicate_id
                    and int(row["record_count"]) == 3
                    for row in duplicate_id_rows
                )
            )

            duplicate_inspection_path = (
                target_dir / "duplicate_shisetsu_id_nendo_records.csv"
            )
            with duplicate_inspection_path.open(
                encoding="utf-8",
                newline="",
            ) as input_file:
                duplicate_inspection_rows = list(csv.DictReader(input_file))

            self.assertEqual(len(duplicate_inspection_rows), 4)
            self.assertEqual(
                Counter(
                    row["source"] for row in duplicate_inspection_rows
                ),
                Counter({"all": 2, "lastest": 2}),
            )
            self.assertTrue(
                all(
                    row["shisetsu_id"] == duplicate_id
                    and int(row["tenken.nendo"]) == 2021
                    for row in duplicate_inspection_rows
                )
            )


if __name__ == "__main__":
    unittest.main()
