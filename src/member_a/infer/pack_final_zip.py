"""把 hengzhou_final_v01 四件套 + SHA256SUMS.txt 打成 zip，供 B/C 网盘交接。

结构与 candidate 包一致：顶层目录 hengzhou_final_v01/，内含 5 个文件。
大件（prob 120 MB、unc 124 MB）不入 git，只留 zip 在外置盘目录。

用法：
    python -m src.member_a.infer.pack_final_zip
产物：
    成员A产出/04_栅格结果/hengzhou_final_v01.zip
    成员A产出/04_栅格结果/hengzhou_final_v01.zip.sha256.txt
"""

from __future__ import annotations

import hashlib
import zipfile

from src.member_a.common import ROOT

RAST = ROOT / "成员A产出" / "04_栅格结果"
SRC = RAST / "hengzhou_final_v01"
ZIP = RAST / "hengzhou_final_v01.zip"

FILES = [
    "hengzhou_flood_probability_final_v01.tif",
    "hengzhou_flood_mask_final_v01.tif",
    "hengzhou_flood_uncertainty_final_v01.tif",
    "hengzhou_flood_model_metadata_final_v01.json",
    "SHA256SUMS.txt",
]


def sha256_of(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(1 << 22), b""):
            h.update(blk)
    return h.hexdigest()


def main() -> int:
    missing = [n for n in FILES if not (SRC / n).exists()]
    if missing:
        print(f"[!] 缺文件: {missing}")
        return 1
    with zipfile.ZipFile(ZIP, "w", zipfile.ZIP_DEFLATED) as zf:
        for n in FILES:
            p = SRC / n
            zf.write(p, arcname=f"hengzhou_final_v01/{n}")
            print(f"  + {n}  {p.stat().st_size / 1e6:.1f} MB")
    digest = sha256_of(ZIP)
    side = ZIP.with_suffix(".zip.sha256.txt")
    side.write_text(f"{digest}  {ZIP.name}\n", encoding="utf-8")
    print(f"\n[zip] {ZIP.relative_to(ROOT)}  {ZIP.stat().st_size / 1e6:.1f} MB")
    print(f"[sha] {digest}")
    print(f"[side] {side.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
