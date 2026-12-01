"""取得範囲を指定してxROADの橋梁データを取得し、スナップショットとマニフェストを出力する。

保存方式は docs/architecture/raw-data-storage.md、
取得範囲と正常な全件取得の条件は docs/architecture/fetch-scope-and-observation.md に従う。
"""
import argparse
import hashlib
import json
import logging
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
import zstandard

API_BASE_URL = "https://road-structures-db.mlit.go.jp/xROAD/api"
API_VERSION = "v1"
# xROAD APIの仕様上、最新情報のエンドポイント名は "lastest"
ENDPOINTS = ("bridges", "bridges/lastest")
PAGE_SIZE = 5000
REQUEST_TIMEOUT_SECONDS = 60
MAX_ATTEMPTS = 3
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
ZSTD_LEVEL = 19
MANIFEST_VERSION = 1
DEFAULT_OUTPUT_DIR = Path("data/snapshots")
WORK_DIR_NAME = ".tmp"
JST = ZoneInfo("Asia/Tokyo")
REPOSITORY_ROOT = Path(__file__).resolve().parents[1]

# 政令市の市区町村コード。行政区のコードで登録された橋梁は、政令市のコードでは取得できない
DESIGNATED_CITY_CODES = {
    "011002", "041009", "111007", "121002", "141003",
    "141305", "141500", "151009", "221007", "221309",
    "231002", "261009", "271004", "271403", "281000",
    "331007", "341002", "401005", "401307", "431001",
}


class IncompleteFetchError(Exception):
    """取得を続けても正常な全件取得にならないことが分かった"""


@dataclass(frozen=True)
class Scope:
    scope_type: str
    scope_code: str | None

    def query_params(self) -> dict[str, str]:
        if self.scope_type == "prefecture":
            return {"pref": self.scope_code}
        if self.scope_type == "municipality":
            return {"city": self.scope_code}
        return {}

    def directory(self, root: Path) -> Path:
        if self.scope_code is None:
            return root / self.scope_type
        return root / self.scope_type / self.scope_code


def validate_prefecture_code(value: str) -> str:
    if len(value) != 2 or not value.isascii() or not value.isdigit():
        raise ValueError("都道府県コードは2桁の半角数字で入力してください")
    if not 1 <= int(value) <= 47:
        raise ValueError("都道府県コードは01～47で入力してください")
    return value


def validate_municipality_code(value: str) -> str:
    if len(value) != 6 or not value.isascii() or not value.isdigit():
        raise ValueError("市区町村コードは6桁の半角数字で入力してください")
    validate_prefecture_code(value[:2])

    weighted_num = sum(int(value[i]) * (6 - i) for i in range(5))
    check_digit = (11 - (weighted_num % 11)) % 10
    if check_digit != int(value[5]):
        raise ValueError("市区町村コードのチェックディジットが正しくありません")
    return value


def municipality_scope_warnings(municipality_code: str) -> list[str]:
    warnings = [
        "市区町村単位の取得には、市区町村コードが空の橋梁は含まれません"
    ]
    if municipality_code in DESIGNATED_CITY_CODES:
        warnings.append(
            f"{municipality_code}は政令市です。行政区のコードで登録された橋梁は含まれません。"
            "漏れなく取得するには都道府県単位で取得してください"
        )
    return warnings


def endpoint_url(endpoint: str) -> str:
    return f"{API_BASE_URL}/{API_VERSION}/{endpoint}"


def fetch_page(url: str, params: dict) -> dict:
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = requests.get(url, params=params, timeout=REQUEST_TIMEOUT_SECONDS)
            if response.status_code in RETRYABLE_STATUS_CODES and attempt < MAX_ATTEMPTS:
                logging.warning(
                    "再試行します: status=%d, attempt=%d, params=%s",
                    response.status_code, attempt, params,
                )
                time.sleep(attempt)
                continue
            response.raise_for_status()
            return response.json()
        except (requests.ConnectionError, requests.Timeout) as error:
            if attempt == MAX_ATTEMPTS:
                raise
            logging.warning(
                "再試行します: error=%s, attempt=%d, params=%s",
                error, attempt, params,
            )
            time.sleep(attempt)
    raise RuntimeError("到達しない")


def collect_key_paths(value, prefix: str, paths: set[str]) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            collect_key_paths(child, f"{prefix}.{key}" if prefix else key, paths)
    elif isinstance(value, list):
        list_path = f"{prefix}[]"
        paths.add(list_path)
        for child in value:
            if isinstance(child, (dict, list)):
                collect_key_paths(child, list_path, paths)
    else:
        paths.add(prefix)


def git_state() -> dict:
    def run(*args: str) -> str | None:
        try:
            result = subprocess.run(
                ["git", *args],
                cwd=REPOSITORY_ROOT,
                capture_output=True,
                text=True,
                check=True,
            )
        except (OSError, subprocess.CalledProcessError):
            return None
        return result.stdout.strip()

    commit = run("rev-parse", "HEAD")
    status = run("status", "--porcelain")
    return {
        "git_commit": commit,
        "git_dirty": None if status is None else bool(status),
    }


class SnapshotWriter:
    """レコードを1行ずつ書き出し、無圧縮のSHA-256・バイト数・項目構成・shisetsu_idを集計する"""

    def __init__(self, path: Path):
        self.path = path
        self.file = path.open("wb")
        self.sha256 = hashlib.sha256()
        self.bytes = 0
        self.record_count = 0
        self.shisetsu_ids: set = set()
        self.key_paths: set[str] = set()

    def write(self, record: dict) -> None:
        line = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
        self.file.write(line)
        self.sha256.update(line)
        self.bytes += len(line)
        self.record_count += 1
        self.shisetsu_ids.add(record.get("shisetsu_id"))
        collect_key_paths(record, "", self.key_paths)

    def close(self) -> None:
        self.file.close()


def download(url: str, base_params: dict, writer: SnapshotWriter) -> int | None:
    """全ページを取得して書き出し、取得開始時の resultset.count を返す"""
    reported_count: int | None = None
    offset = 0
    while True:
        page = fetch_page(url, {**base_params, "limit": PAGE_SIZE, "offset": offset})
        resultset = page.get("resultset") or {}
        if resultset.get("is_error"):
            raise IncompleteFetchError(f"APIがエラーを返しました: {resultset}")

        result = page.get("result")
        count = resultset.get("count")
        if not isinstance(result, list) or not isinstance(count, int):
            raise IncompleteFetchError("応答の形式が想定と異なります")

        if reported_count is None:
            reported_count = count
        elif count != reported_count:
            raise IncompleteFetchError(
                f"取得途中で総件数が変化しました: {reported_count} -> {count}"
            )

        for record in result:
            writer.write(record)
        offset += len(result)
        logging.info("取得済: %d/%d件", writer.record_count, reported_count)

        if writer.record_count >= reported_count:
            return reported_count
        if not result:
            raise IncompleteFetchError(
                f"未完了なのに空のページが返りました: {writer.record_count}/{reported_count}件"
            )


def compress(source: Path, destination: Path) -> None:
    compressor = zstandard.ZstdCompressor(level=ZSTD_LEVEL, threads=-1)
    with source.open("rb") as src, destination.open("wb") as dst:
        compressor.copy_stream(src, dst)


def write_json_atomically(path: Path, data: dict) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    temporary.replace(path)


def fetch_snapshot(scope: Scope, endpoint: str, output_dir: Path) -> tuple[dict, Path]:
    """1回の取得を行い、スナップショットとマニフェストを出力する。マニフェストとその場所を返す"""
    if endpoint not in ENDPOINTS:
        raise ValueError(f"未対応のエンドポイントです: {endpoint}")

    warnings: list[str] = []
    if scope.scope_type == "municipality":
        warnings = municipality_scope_warnings(scope.scope_code)
        for message in warnings:
            logging.warning(message)

    started_at = datetime.now(JST)
    stem = f"{started_at.strftime('%Y%m%dT%H%M%S%z')}_{endpoint.replace('/', '-')}"
    destination_dir = scope.directory(output_dir)
    work_dir = output_dir / WORK_DIR_NAME / stem
    work_dir.mkdir(parents=True, exist_ok=False)
    destination_dir.mkdir(parents=True, exist_ok=True)

    url = endpoint_url(endpoint)
    base_params = scope.query_params()
    writer = SnapshotWriter(work_dir / "records.jsonl")
    reported_count: int | None = None
    error: str | None = None
    logging.info("取得開始: scope=%s, endpoint=%s", scope, endpoint)
    try:
        reported_count = download(url, base_params, writer)
    except (IncompleteFetchError, requests.RequestException, ValueError) as exc:
        error = f"{type(exc).__name__}: {exc}"
        logging.error("取得が正常に完了しませんでした: %s", error)
    finally:
        writer.close()
    finished_at = datetime.now(JST)

    incomplete_reasons = []
    if error is not None:
        incomplete_reasons.append(error)
    if reported_count is not None and writer.record_count != reported_count:
        incomplete_reasons.append(
            f"取得件数がresultset.countと一致しません: {writer.record_count}/{reported_count}件"
        )
    if len(writer.shisetsu_ids) != writer.record_count:
        incomplete_reasons.append(
            "shisetsu_idの種類数が取得件数と一致しません: "
            f"{len(writer.shisetsu_ids)}/{writer.record_count}件"
        )

    raw_path = destination_dir / f"{stem}.jsonl.zst"
    compressing_path = work_dir / raw_path.name
    compress(writer.path, compressing_path)
    compressing_path.replace(raw_path)

    key_paths = sorted(writer.key_paths)
    manifest = {
        "manifest_version": MANIFEST_VERSION,
        "scope": {"type": scope.scope_type, "code": scope.scope_code},
        "request": {
            "base_url": API_BASE_URL,
            "api_version": API_VERSION,
            "endpoint": endpoint,
            "params": {**base_params, "limit": PAGE_SIZE},
        },
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "reported_count": reported_count,
        "fetched_count": writer.record_count,
        "distinct_shisetsu_id_count": len(writer.shisetsu_ids),
        "is_complete": not incomplete_reasons,
        "incomplete_reasons": incomplete_reasons,
        "warnings": warnings,
        "raw": {
            "file": raw_path.name,
            "compression": "zstd",
            "zstd_level": ZSTD_LEVEL,
            "uncompressed_sha256": writer.sha256.hexdigest(),
            "uncompressed_bytes": writer.bytes,
            "compressed_bytes": raw_path.stat().st_size,
        },
        "record_schema": {
            "key_paths": key_paths,
            "sha256": hashlib.sha256("\n".join(key_paths).encode("utf-8")).hexdigest(),
        },
        "script": {"name": "scripts/fetch_snapshot.py", **git_state()},
    }

    # マニフェストは最後に書く。マニフェストがあることが、取得が終わったスナップショットの印になる
    manifest_path = destination_dir / f"{stem}.manifest.json"
    write_json_atomically(manifest_path, manifest)
    shutil.rmtree(work_dir)

    logging.info(
        "取得終了: is_complete=%s, fetched=%d, manifest=%s",
        manifest["is_complete"], writer.record_count, manifest_path,
    )
    return manifest, manifest_path


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="xROADの橋梁データを取得し、スナップショットとマニフェストを出力する"
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("-n", "--nationwide", action="store_true", help="全国を取得する")
    group.add_argument("-p", "--prefecture", help="都道府県コード（2桁）")
    group.add_argument("-m", "--municipality", help="市区町村コード（6桁）")
    parser.add_argument(
        "--endpoint", choices=ENDPOINTS, default="bridges",
        help="取得するエンドポイント（既定: bridges）",
    )
    parser.add_argument(
        "--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR,
        help=f"出力先（既定: {DEFAULT_OUTPUT_DIR}）",
    )
    args = parser.parse_args(argv)

    try:
        if args.prefecture is not None:
            validate_prefecture_code(args.prefecture)
        if args.municipality is not None:
            validate_municipality_code(args.municipality)
    except ValueError as error:
        parser.error(str(error))
    return args


def scope_from_args(args: argparse.Namespace) -> Scope:
    if args.nationwide:
        return Scope("nationwide", None)
    if args.prefecture is not None:
        return Scope("prefecture", args.prefecture)
    return Scope("municipality", args.municipality)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    manifest, _ = fetch_snapshot(scope_from_args(args), args.endpoint, args.output_dir)
    return 0 if manifest["is_complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
