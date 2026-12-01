import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import zstandard

from scripts import fetch_snapshot as target
from scripts import verify_snapshot


def record(shisetsu_id: str, name: str = "テスト橋") -> dict:
    return {
        "shisetsu_id": shisetsu_id,
        "shisetsu_kubun": 1,
        "koushin_nichiji": "2026-01-01T00:00:00+09:00",
        "kanrisya_code": "112348",
        "syogen": {
            "shisetsu": {"meisyou": name},
            "gyousei_kuiki": {"todoufuken_code": "11", "shikuchouson_code": "112348"},
            "ichi": {"ido": 35.8, "keido": 139.8},
        },
        "tenken": {"nendo": 2024, "kiroku": {"hantei_kubun": "2"}},
    }


def page(records: list[dict], count: int) -> dict:
    return {
        "metadata": {"title": "test"},
        "resultset": {"is_error": False, "count": count, "limit": 5000, "offset": 0},
        "result": records,
    }


def response(body: dict | None = None, status_code: int = 200) -> Mock:
    mock = Mock()
    mock.status_code = status_code
    mock.json.return_value = body
    if status_code >= 400:
        mock.raise_for_status.side_effect = target.requests.HTTPError(
            f"{status_code} Error"
        )
    else:
        mock.raise_for_status.return_value = None
    return mock


class FetchSnapshotTest(unittest.TestCase):
    def setUp(self):
        self.output_dir = Path(tempfile.mkdtemp())
        patcher = patch.object(target, "PAGE_SIZE", 2)
        patcher.start()
        self.addCleanup(patcher.stop)
        sleep_patcher = patch.object(target.time, "sleep")
        sleep_patcher.start()
        self.addCleanup(sleep_patcher.stop)

    def run_fetch(self, responses, scope=None, endpoint="bridges"):
        scope = scope or target.Scope("municipality", "112348")
        with patch.object(target.requests, "get", side_effect=responses) as mock_get:
            manifest, manifest_path = target.fetch_snapshot(
                scope, endpoint, self.output_dir
            )
        return manifest, manifest_path, mock_get

    def read_records(self, manifest_path: Path, manifest: dict) -> list[dict]:
        raw_path = manifest_path.parent / manifest["raw"]["file"]
        data = zstandard.ZstdDecompressor().stream_reader(raw_path.open("rb")).read()
        return [json.loads(line) for line in data.decode("utf-8").splitlines()]

    def test_writes_complete_snapshot_and_manifest(self):
        records = [record("35.00001,139.00001"), record("35.00002,139.00002"),
                   record("35.00003,139.00003")]
        manifest, manifest_path, mock_get = self.run_fetch([
            response(page(records[:2], 3)),
            response(page(records[2:], 3)),
        ])

        self.assertTrue(manifest["is_complete"])
        self.assertEqual(manifest["incomplete_reasons"], [])
        self.assertEqual(manifest["reported_count"], 3)
        self.assertEqual(manifest["fetched_count"], 3)
        self.assertEqual(manifest["distinct_shisetsu_id_count"], 3)
        self.assertEqual(manifest["scope"], {"type": "municipality", "code": "112348"})
        self.assertEqual(manifest["request"]["params"], {"city": "112348", "limit": 2})
        self.assertEqual(manifest["request"]["api_version"], "v1")
        self.assertIn("syogen.ichi.ido", manifest["record_schema"]["key_paths"])
        self.assertEqual(self.read_records(manifest_path, manifest), records)
        self.assertEqual(
            manifest_path.parent, self.output_dir / "municipality" / "112348"
        )
        self.assertTrue(manifest["raw"]["file"].endswith("_bridges.jsonl.zst"))
        self.assertEqual(
            [call.kwargs["params"]["offset"] for call in mock_get.call_args_list],
            [0, 2],
        )
        self.assertEqual(verify_snapshot.verify(manifest_path), [])
        # 作業用の一時ファイルは残らない
        self.assertEqual(list((self.output_dir / ".tmp").iterdir()), [])

    def test_marks_incomplete_when_count_changes(self):
        manifest, manifest_path, _ = self.run_fetch([
            response(page([record("35.00001,139.00001"), record("35.00002,139.00002")], 3)),
            response(page([record("35.00003,139.00003")], 4)),
        ])

        self.assertFalse(manifest["is_complete"])
        self.assertTrue(
            any("総件数が変化" in reason for reason in manifest["incomplete_reasons"])
        )
        # 正常でない取得もマニフェストで区別して保存する
        self.assertTrue(manifest_path.is_file())
        self.assertEqual(manifest["fetched_count"], 2)
        self.assertEqual(verify_snapshot.verify(manifest_path), [])

    def test_marks_incomplete_when_ids_are_duplicated(self):
        manifest, _, _ = self.run_fetch([
            response(page([record("35.00001,139.00001"), record("35.00002,139.00002")], 3)),
            response(page([record("35.00002,139.00002")], 3)),
        ])

        self.assertFalse(manifest["is_complete"])
        self.assertEqual(manifest["distinct_shisetsu_id_count"], 2)
        self.assertTrue(
            any("種類数" in reason for reason in manifest["incomplete_reasons"])
        )

    def test_marks_incomplete_when_page_is_empty_before_finishing(self):
        manifest, _, _ = self.run_fetch([
            response(page([record("35.00001,139.00001"), record("35.00002,139.00002")], 3)),
            response(page([], 3)),
        ])

        self.assertFalse(manifest["is_complete"])
        self.assertTrue(
            any("空のページ" in reason for reason in manifest["incomplete_reasons"])
        )

    def test_marks_incomplete_when_http_errors_continue(self):
        manifest, manifest_path, mock_get = self.run_fetch(
            [response(status_code=503)] * target.MAX_ATTEMPTS
        )

        self.assertFalse(manifest["is_complete"])
        self.assertEqual(manifest["fetched_count"], 0)
        self.assertEqual(mock_get.call_count, target.MAX_ATTEMPTS)
        self.assertTrue(manifest_path.is_file())

    def test_unexpected_failure_leaves_no_snapshot(self):
        with self.assertRaises(RuntimeError):
            self.run_fetch([
                response(page([record("35.00001,139.00001"), record("35.00002,139.00002")], 3)),
                RuntimeError("想定外の失敗"),
            ])

        # 処理が中断した取得は、マニフェストもスナップショットも残さない
        destination = self.output_dir / "municipality" / "112348"
        self.assertEqual(list(destination.iterdir()), [])

    def test_retries_retryable_status_then_succeeds(self):
        records = [record("35.00001,139.00001")]
        manifest, _, mock_get = self.run_fetch([
            response(status_code=503),
            response(page(records, 1)),
        ])

        self.assertTrue(manifest["is_complete"])
        self.assertEqual(mock_get.call_count, 2)

    def test_records_warnings_for_designated_city(self):
        manifest, _, _ = self.run_fetch(
            [response(page([record("32.80000,130.70000")], 1))],
            scope=target.Scope("municipality", "431001"),
        )

        self.assertEqual(len(manifest["warnings"]), 2)
        self.assertIn("政令市", manifest["warnings"][1])

    def test_nationwide_and_lastest_paths(self):
        manifest, manifest_path, mock_get = self.run_fetch(
            [response(page([record("35.00001,139.00001")], 1))],
            scope=target.Scope("nationwide", None),
            endpoint="bridges/lastest",
        )

        self.assertEqual(manifest_path.parent, self.output_dir / "nationwide")
        self.assertTrue(manifest["raw"]["file"].endswith("_bridges-lastest.jsonl.zst"))
        self.assertEqual(manifest["request"]["params"], {"limit": 2})
        self.assertTrue(mock_get.call_args.args[0].endswith("/v1/bridges/lastest"))
        self.assertEqual(manifest["warnings"], [])


class VerifySnapshotTest(unittest.TestCase):
    def test_detects_tampered_manifest(self):
        output_dir = Path(tempfile.mkdtemp())
        with patch.object(target.requests, "get",
                          return_value=response(page([record("35.00001,139.00001")], 1))):
            _, manifest_path = target.fetch_snapshot(
                target.Scope("prefecture", "11"), "bridges", output_dir
            )

        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["raw"]["uncompressed_sha256"] = "0" * 64
        manifest["fetched_count"] = 2
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        problems = verify_snapshot.verify(manifest_path)
        self.assertTrue(any("SHA-256" in problem for problem in problems))
        self.assertTrue(any("行数" in problem for problem in problems))


class ValidateCodeTest(unittest.TestCase):
    def test_rejects_invalid_codes(self):
        with self.assertRaises(ValueError):
            target.validate_prefecture_code("48")
        with self.assertRaises(ValueError):
            target.validate_municipality_code("112349")
        self.assertEqual(target.validate_municipality_code("112348"), "112348")

    def test_designated_city_codes_are_valid(self):
        for code in target.DESIGNATED_CITY_CODES:
            with self.subTest(code=code):
                self.assertEqual(target.validate_municipality_code(code), code)


if __name__ == "__main__":
    unittest.main()
