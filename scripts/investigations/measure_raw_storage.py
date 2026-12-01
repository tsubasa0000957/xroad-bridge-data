import argparse
import gzip
import hashlib
import json
import logging
import shutil
from collections import Counter
from datetime import datetime
from pathlib import Path

try:
    import zstandard
except ImportError:  # zstdは任意。なければgzipだけを測る
    zstandard = None


SUMMARY_FILENAME = "raw_storage_summary.json"
LOG_FILENAME = "raw_storage_measurement.log"
GZIP_LEVEL = 6
ZSTD_LEVELS = (3, 19)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="全国取得のrawデータを保存する場合の容量と更新状況を測る"
    )
    parser.add_argument("target_dir", type=Path)
    parser.add_argument(
        "--since",
        required=True,
        help="比較の基準日時（ISO 8601）。koushin_nichijiがこれより新しい件数を数える",
    )
    args = parser.parse_args()
    if not (args.target_dir / "all.jsonl").is_file():
        parser.error("all.jsonlが存在しません")
    return args


def compressed_size_gzip(source: Path, work_dir: Path) -> int:
    output = work_dir / f"{source.name}.gz"
    with source.open("rb") as src, gzip.open(
        output, "wb", compresslevel=GZIP_LEVEL
    ) as dst:
        shutil.copyfileobj(src, dst)
    size = output.stat().st_size
    output.unlink()
    return size


def compressed_size_zstd(source: Path, work_dir: Path, level: int) -> int:
    output = work_dir / f"{source.name}.zst"
    compressor = zstandard.ZstdCompressor(level=level, threads=-1)
    with source.open("rb") as src, output.open("wb") as dst:
        compressor.copy_stream(src, dst)
    size = output.stat().st_size
    output.unlink()
    return size


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def summarize_records(path: Path, since: datetime) -> dict:
    record_count = 0
    updated_since = 0
    missing_update_time = 0
    by_month: Counter[str] = Counter()
    inspection_years: Counter[str] = Counter()

    with path.open(encoding="utf-8") as source:
        for line in source:
            if not line.strip():
                continue
            record = json.loads(line)
            record_count += 1

            raw_update_time = record.get("koushin_nichiji")
            if not raw_update_time:
                missing_update_time += 1
            else:
                update_time = datetime.fromisoformat(raw_update_time)
                by_month[update_time.strftime("%Y-%m")] += 1
                if update_time > since:
                    updated_since += 1

            tenken = record.get("tenken") or {}
            inspection_years[str(tenken.get("nendo"))] += 1

    return {
        "record_count": record_count,
        "updated_since": updated_since,
        "missing_update_time": missing_update_time,
        "koushin_nichiji_by_month": dict(sorted(by_month.items())),
        "latest_inspection_year_counts": dict(sorted(inspection_years.items())),
    }


def main() -> None:
    args = parse_args()
    target_dir: Path = args.target_dir
    since = datetime.fromisoformat(args.since)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.FileHandler(target_dir / LOG_FILENAME, encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )

    source = target_dir / "all.jsonl"
    logging.info("計測開始: input=%s", source)
    summary: dict = {
        "input": str(source),
        "since": since.isoformat(),
        "raw_bytes": source.stat().st_size,
        "sha256": sha256_of(source),
        "gzip_level": GZIP_LEVEL,
        "gzip_bytes": compressed_size_gzip(source, target_dir),
    }
    if zstandard is not None:
        for level in ZSTD_LEVELS:
            summary[f"zstd_level{level}_bytes"] = compressed_size_zstd(
                source, target_dir, level
            )
    summary.update(summarize_records(source, since))

    output = target_dir / SUMMARY_FILENAME
    output.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    logging.info("計測完了: output=%s", output)


if __name__ == "__main__":
    main()
