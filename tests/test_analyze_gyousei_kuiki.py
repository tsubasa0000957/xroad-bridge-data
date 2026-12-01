import csv
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = (
    REPOSITORY_ROOT
    / "scripts/investigations/analyze_gyousei_kuiki.py"
)


def make_record(
        shisetsu_id: str,
        name: str,
        gyousei_kuiki,
        latitude: float,
        longitude: float,
        kanrisya_code: str = "112348",
        manager_kubun: str = "5",
        manager_name: str = "八潮市",
) -> dict:
    return {
        "shisetsu_id": shisetsu_id,
        "shisetsu_kubun": 1,
        "koushin_nichiji": "2026-01-01T00:00:00+09:00",
        "kanrisya_code": kanrisya_code,
        "syogen": {
            "shisetsu": {"meisyou": name},
            "kanrisya": {
                "kubun": manager_kubun,
                "meisyou": manager_name,
                "jimusyo": manager_name,
            },
            "gyousei_kuiki": gyousei_kuiki,
            "ichi": {"ido": latitude, "keido": longitude},
        },
        "tenken": {"nendo": 2024},
    }


def yashio() -> dict:
    return {
        "todoufuken_code": "11",
        "todoufuken_mei": "埼玉県",
        "shikuchouson_code": "112348",
        "shikuchouson_mei": "八潮市",
    }


def adachi() -> dict:
    return {
        "todoufuken_code": "13",
        "todoufuken_mei": "東京都",
        "shikuchouson_code": "131211",
        "shikuchouson_mei": "足立区",
    }


def read_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as csv_file:
        return list(csv.DictReader(csv_file))


class AnalyzeGyouseiKuikiTest(unittest.TestCase):
    def run_analysis(self, records: list[dict]) -> Path:
        temp_dir = Path(tempfile.mkdtemp())
        with (temp_dir / "all.jsonl").open("w", encoding="utf-8") as f:
            for record in records:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")

        subprocess.run(
            [sys.executable, str(SCRIPT_PATH), str(temp_dir)],
            check=True,
            capture_output=True,
            text=True,
        )
        return temp_dir

    def summary(self, output_dir: Path) -> dict[str, str]:
        rows = read_csv(output_dir / "gyousei_kuiki_summary.csv")
        return {row["item"]: row["value"] for row in rows}

    def test_counts_structure_and_code_issues(self):
        prefix_mismatch = yashio() | {"todoufuken_code": "13"}
        bad_check_digit = yashio() | {"shikuchouson_code": "112349"}
        blank_municipality = yashio() | {
            "shikuchouson_code": "",
            "shikuchouson_mei": "",
        }
        records = [
            make_record("35.80500,139.80500", "市区町村空欄橋", blank_municipality, 35.805, 139.805),
            make_record("35.80000,139.80000", "正常橋", yashio(), 35.80, 139.80),
            make_record("35.80100,139.80100", "配列橋", [yashio(), adachi()], 35.801, 139.801),
            make_record("35.80200,139.80200", "欠損橋", None, 35.802, 139.802),
            make_record("35.80300,139.80300", "先頭不一致橋", prefix_mismatch, 35.803, 139.803),
            make_record("35.80400,139.80400", "検査数字不正橋", bad_check_digit, 35.804, 139.804),
        ]
        output_dir = self.run_analysis(records)
        summary = self.summary(output_dir)

        self.assertEqual(summary["総レコード数"], "6")
        self.assertEqual(summary["gyousei_kuikiがオブジェクト"], "4")
        self.assertEqual(summary["gyousei_kuikiが配列"], "1")
        self.assertEqual(summary["gyousei_kuikiがない"], "1")
        # 空文字の市区町村コードは欠損として数え、先頭2桁や検査数字の不正には含めない
        self.assertEqual(summary["市区町村コードがない"], "1")
        self.assertEqual(
            summary["市区町村コードの先頭2桁が都道府県コードと異なる"], "1"
        )
        self.assertEqual(
            summary["市区町村コードの形式またはチェックディジットが不正"], "1"
        )

    def test_detects_designated_city_ward_and_manager_mismatch(self):
        saitama_kita = {
            "todoufuken_code": "11",
            "todoufuken_mei": "埼玉県",
            "shikuchouson_code": "111023",
            "shikuchouson_mei": "さいたま市北区",
        }
        records = [
            make_record("35.90000,139.60000", "区橋", saitama_kita, 35.90, 139.60,
                        kanrisya_code="111007", manager_kubun="4",
                        manager_name="さいたま市"),
            make_record("35.80000,139.80000", "八潮橋", yashio(), 35.80, 139.80),
            make_record("35.70000,139.80000", "足立橋", adachi(), 35.70, 139.80,
                        kanrisya_code="131211", manager_name="足立区"),
        ]
        output_dir = self.run_analysis(records)
        summary = self.summary(output_dir)

        # 東京都の特別区は政令市の行政区として数えない
        self.assertEqual(summary["政令市の行政区コード"], "1")
        self.assertEqual(summary["うち管理者コードと市区町村コードが異なる"], "1")
        mismatches = read_csv(output_dir / "gyousei_kuiki_manager_mismatches.csv")
        self.assertEqual(mismatches[0]["facility_name"], "区橋")

    def test_finds_near_pairs_only_across_municipalities(self):
        records = [
            # 境界の川を挟んだ同名の橋（約11m）
            make_record("35.81000,139.84000", "境橋", yashio(), 35.81000, 139.84000),
            make_record("35.81010,139.84000", "境橋", adachi(), 35.81010, 139.84000,
                        kanrisya_code="131211", manager_name="足立区"),
            # 同じ市区町村内の近接は対象外
            make_record("35.82000,139.85000", "市内橋A", yashio(), 35.82000, 139.85000),
            make_record("35.82005,139.85000", "市内橋B", yashio(), 35.82005, 139.85000),
            # 市区町村は異なるが離れている
            make_record("35.83000,139.86000", "遠い橋", adachi(), 35.83000, 139.86000,
                        kanrisya_code="131211", manager_name="足立区"),
            # 座標が0,0の橋は探索しない
            make_record("0,0", "座標不正橋", adachi(), 0.0, 0.0,
                        kanrisya_code="131211", manager_name="足立区"),
        ]
        output_dir = self.run_analysis(records)
        pairs = read_csv(output_dir / "cross_municipality_near_pairs.csv")

        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0]["facility_name_1"], "境橋")
        self.assertEqual(pairs[0]["same_facility_name"], "True")
        self.assertLess(float(pairs[0]["distance_meters"]), 12.0)

    def test_reports_manager_code_with_multiple_names(self):
        records = [
            make_record("35.80000,139.80000", "橋A", yashio(), 35.80, 139.80),
            make_record("35.80100,139.80100", "橋B", yashio(), 35.801, 139.801,
                        manager_name="八潮市役所"),
        ]
        output_dir = self.run_analysis(records)
        summary = self.summary(output_dir)
        self.assertEqual(
            summary["管理者コードに区分・名称の組が複数ある管理者コード"], "1"
        )


if __name__ == "__main__":
    unittest.main()
