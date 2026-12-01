"""マニフェストとスナップショットを照合し、取得内容が保存時のままであることを確かめる。

手順は docs/architecture/raw-data-storage.md の「取得内容の再現と検証」に従う。
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

import zstandard


def verify(manifest_path: Path) -> list[str]:
    """不一致の内容を返す。空なら検証に成功している"""
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    raw = manifest["raw"]
    raw_path = manifest_path.parent / raw["file"]
    problems: list[str] = []

    if not raw_path.is_file():
        return [f"スナップショットがありません: {raw_path}"]
    if raw_path.stat().st_size != raw["compressed_bytes"]:
        problems.append("圧縮後のバイト数がマニフェストと一致しません")

    sha256 = hashlib.sha256()
    total_bytes = 0
    line_count = 0
    shisetsu_ids = set()
    decompressor = zstandard.ZstdDecompressor()
    with raw_path.open("rb") as source, decompressor.stream_reader(source) as reader:
        buffer = b""
        while chunk := reader.read(1024 * 1024):
            sha256.update(chunk)
            total_bytes += len(chunk)
            buffer += chunk
            *lines, buffer = buffer.split(b"\n")
            for line in lines:
                line_count += 1
                shisetsu_ids.add(json.loads(line).get("shisetsu_id"))
        if buffer:
            problems.append("最後の行が改行で終わっていません")

    if sha256.hexdigest() != raw["uncompressed_sha256"]:
        problems.append("無圧縮のSHA-256がマニフェストと一致しません")
    if total_bytes != raw["uncompressed_bytes"]:
        problems.append("無圧縮のバイト数がマニフェストと一致しません")
    if line_count != manifest["fetched_count"]:
        problems.append(
            f"行数が取得件数と一致しません: {line_count}/{manifest['fetched_count']}"
        )
    if len(shisetsu_ids) != manifest["distinct_shisetsu_id_count"]:
        problems.append("shisetsu_idの種類数がマニフェストと一致しません")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="マニフェストとスナップショットを照合する"
    )
    parser.add_argument("manifests", nargs="+", type=Path, help="マニフェストのパス")
    args = parser.parse_args(argv)

    failed = False
    for manifest_path in args.manifests:
        problems = verify(manifest_path)
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        status = "正常な全件取得" if manifest["is_complete"] else "正常な全件取得ではない"
        if problems:
            failed = True
            print(f"NG {manifest_path}（{status}）")
            for problem in problems:
                print(f"  - {problem}")
        else:
            print(f"OK {manifest_path}（{status}、{manifest['fetched_count']}件）")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
