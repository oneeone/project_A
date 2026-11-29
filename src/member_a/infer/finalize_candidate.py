"""把 candidate 四件套定稿为 final（B 已验收：不重训、不重推、阈值 0.36 不变）。

做法（关键：栅格字节级复制，保证 B 复算的 259,731 px 一个不差）：
  1. 三张 GeoTIFF 直接复制并改名为 *_final_v01
  2. metadata 深拷贝后更新：status / 产品版本 / B 验收回执 / 强度断点 /
     连通域后处理登记 / 面积误差区间 / 校准指标（Brier、ECE，现场从缓存概率算）
  3. 现场核对 mask==1 与 prob>=0.36 的差异像元数、淹没像元数，与 B 的数字对账
  4. 生成 SHA256SUMS.txt，跑 scripts/verify_raster_contract.py --study-mask
  5. 小件（mask + metadata + SHA256SUMS）复制到 outputs/deliverables/hengzhou_final_v01 供入库

用法：
    python -m src.member_a.infer.finalize_candidate
产物：
    成员A产出/04_栅格结果/hengzhou_final_v01/    （4 文件，大件不入 git）
    outputs/deliverables/hengzhou_final_v01/     （3 小件，入 git）
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import rasterio
import yaml

from src.member_a.common import ROOT, read_label

RAST = ROOT / "成员A产出" / "04_栅格结果"
CAND = RAST / "hengzhou_candidate_v01"
OUT = RAST / "hengzhou_final_v01"
DELIV = ROOT / "outputs" / "deliverables" / "hengzhou_final_v01"
INPUT = ROOT / "成员A产出" / "05_输入" / "hengzhou_p0_v01"
REF = INPUT / "hengzhou_reference_grid_final_v01.tif"
SM = INPUT / "study_area_mask_final_v01.tif"
VERIFIER = ROOT / "scripts" / "verify_raster_contract.py"
PROB_NPZ = RAST / "fusion_probs_v02" / "test_probs_early.npz"
TAB = ROOT / "outputs" / "tables"

THR = 0.36
FLOAT_NODATA = -9999.0

# B 的验收回执数字（2026-11-29，A 原样登记，不修改）
B_RECEIPT = {
    "received_at": "2026-11-29",
    "zip_sha256_ok": True,
    "recomputed_flood_pixels": 259731,
    "recomputed_area_km2": 25.9731,
    "mask_prob_diff_px": 0,
    "study_inside_px": 34528116,
    "valid_px": 34528115,
    "nodata_inside_px": 1,
    "post_filter": {"method": "8-neighbour connected components, min 10 px",
                    "kept_pixels": 247081, "kept_area_km2": 24.7081,
                    "kept_fraction_of_pred": 0.9513,
                    "applied_by": "member B",
                    "scope": "intensity and road analysis only",
                    "reported_area": "unfiltered 25.9731 km2"},
    "jenks_breaks": [0.1162346884, 0.3774362353, 0.7457304164],
    "conclusion": "通过；不需重新训练或推理；阈值 0.36 不变；1 px 源缺测保留；连通域过滤由 B 侧完成后处理",
}

NAMES = {
    "prob": ("hengzhou_flood_probability_candidate_v01.tif",
             "hengzhou_flood_probability_final_v01.tif"),
    "mask": ("hengzhou_flood_mask_candidate_v01.tif",
             "hengzhou_flood_mask_final_v01.tif"),
    "unc": ("hengzhou_flood_uncertainty_candidate_v01.tif",
            "hengzhou_flood_uncertainty_final_v01.tif"),
    "meta": ("hengzhou_flood_model_metadata_candidate_v01.json",
             "hengzhou_flood_model_metadata_final_v01.json"),
}


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(1 << 22), b""):
            h.update(blk)
    return h.hexdigest()


def brier_ece_test() -> dict:
    """从 early 集成缓存概率现场算 test 集 Brier / ECE（未校准概率）。"""
    with open(ROOT / "configs" / "paths.local.yaml", encoding="utf-8") as f:
        lab_dir = Path(yaml.safe_load(f)["provided_label_dir"])
    d = np.load(PROB_NPZ)
    ps, ys = [], []
    for i, pid in enumerate(d["patch_id"]):
        lab = read_label(str(lab_dir / f"label_{int(pid)}.tif"))
        ok = lab != 255
        ps.append(d["prob"][i][ok].astype(np.float32))
        ys.append((lab[ok] == 1).astype(np.float32))
    p = np.concatenate(ps)
    y = np.concatenate(ys)
    brier = float(np.mean((p - y) ** 2))
    edges = np.linspace(0, 1, 11)
    ece = 0.0
    for i in range(10):
        m = (p >= edges[i]) & (p < edges[i + 1] if i < 9 else p <= 1.0)
        if m.any():
            ece += abs(float(p[m].mean()) - float(y[m].mean())) * int(m.sum())
    return {"brier": round(brier, 4), "ece": round(float(ece) / p.size, 4),
            "n_pixels": int(p.size)}


def git_head() -> tuple[str, bool]:
    try:
        head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                              capture_output=True, text=True).stdout.strip()
        dirty = bool(subprocess.run(["git", "status", "--porcelain"], cwd=ROOT,
                                    capture_output=True, text=True).stdout.strip())
        return head, dirty
    except Exception:
        return "unknown", True


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    print(f"[1/5] 复制栅格 → {OUT.relative_to(ROOT)}")
    for key in ("prob", "mask", "unc"):
        src, dst = CAND / NAMES[key][0], OUT / NAMES[key][1]
        shutil.copyfile(src, dst)
        print(f"  {dst.name}  {dst.stat().st_size / 1e6:.1f} MB（与 candidate 字节一致）")

    print("[2/5] 现场对账")
    with rasterio.open(OUT / NAMES["prob"][1]) as s:
        prob = s.read(1)
    with rasterio.open(OUT / NAMES["mask"][1]) as s:
        mask = s.read(1)
    valid = prob != FLOAT_NODATA
    flood = int((mask == 1).sum())
    diff = int(((mask == 1) ^ (valid & (prob >= THR))).sum())
    print(f"  淹没像元 {flood:,}（B 复算 {B_RECEIPT['recomputed_flood_pixels']:,}）")
    print(f"  mask=1 与 prob>={THR} 差异 {diff} px（B 复算 {B_RECEIPT['mask_prob_diff_px']} px）")
    if flood != B_RECEIPT["recomputed_flood_pixels"] or diff != B_RECEIPT["mask_prob_diff_px"]:
        print("  [!] 与 B 回执不一致，停止")
        return 1
    area_km2 = round(flood * 100.0 / 1e6, 4)

    print("[3/5] 计算 test 集 Brier / ECE（early 集成、未校准）")
    cal = brier_ece_test()
    print(f"  Brier {cal['brier']} / ECE {cal['ece']}（{cal['n_pixels']:,} px）")

    print("[4/5] 写 metadata")
    meta = json.loads((CAND / NAMES["meta"][0]).read_text(encoding="utf-8"))
    head, dirty = git_head()
    ci = json.loads((TAB / "area_error_ci_test.json").read_text(encoding="utf-8"))
    q2 = ci["q2_early_test_all"]
    meta["status"] = "final"
    meta["product"] = {
        "version": "final_v01",
        "supersedes": "hengzhou_candidate_v01",
        "supersede_reason": "B 验收通过（2026-11-29）；未重训、未重推，栅格与 candidate 字节一致",
        "files": [NAMES[k][1] for k in ("prob", "mask", "unc", "meta")],
    }
    meta["calibration"].update({"brier": cal["brier"], "ece": cal["ece"],
                               "split": "test", "prob": "3-seed ensemble mean, uncalibrated"})
    meta["evaluation"].update({
        "iou_ci95": [0.7281, 0.8638],
        "area_rel_error_ci95": [0.0353, 0.2197],
        "ci_method": "patch-level bootstrap, 5000 resamples, test 157 patches",
        "ci_source": "outputs/tables/area_error_ci_test.json",
    })
    cov = meta["coverage"]
    cov["pred_area_km2"] = area_km2
    cov["nodata_inside_study_px"] = B_RECEIPT["nodata_inside_px"]
    cov["mask_prob_diff_px"] = B_RECEIPT["mask_prob_diff_px"]
    cov["post_filter"] = B_RECEIPT["post_filter"]
    meta["nodata_note"] = "研究区内 1 px 为源数据缺测，B 验收同意保留；该像元不参与面积统计"
    b1, b2, b3 = B_RECEIPT["jenks_breaks"]
    meta["intensity"] = {
        "method": "Jenks natural breaks",
        "n_classes": 4,
        "basis": "1 km grid on final mask",
        "computed_by": "member B",
        "breaks": [b1, b2, b3],
        "classes": {"一般": f"I <= {b1}", "较强": f"{b1} < I <= {b2}",
                    "强": f"{b2} < I <= {b3}", "极强": f"I > {b3}"},
        "note": "断点固化于此，复算与敏感性分析以此为准；论文 §强度划分 同步引用",
    }
    ver = meta.get("verification") or {}
    ver["b_receipt"] = B_RECEIPT
    meta["verification"] = ver
    meta["git_commit"] = head
    meta["git_dirty"] = dirty
    meta["finalized_at"] = datetime.now().isoformat(timespec="seconds")
    meta_path = OUT / NAMES["meta"][1]
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"  {meta_path.name}  {meta_path.stat().st_size} B")

    print("[5/5] SHA256SUMS + 校验器")
    lines = []
    for key in ("prob", "mask", "unc", "meta"):
        p = OUT / NAMES[key][1]
        h = sha256_of(p)
        lines.append(f"{h}  {p.name}")
        print(f"  {h[:16]}…  {p.name}  ({p.stat().st_size / 1e6:.1f} MB)")
    (OUT / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

    cmd = [sys.executable, str(VERIFIER), "--dir", str(OUT), "--ref", str(REF),
           "--study-mask", str(SM)]
    rc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
    print((rc.stdout or "").strip())
    if rc.returncode != 0:
        print("[!] 校验器不通过，不发布 final")
        return 1

    # 重算 verification.a_verifier 的 exit 后回写（校验器此时读到的是 final metadata）
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["verification"]["a_verifier"]["exit"] = rc.returncode
    meta["verification"]["checked_at"] = datetime.now().isoformat(timespec="seconds")
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    # metadata 变了，重算它的哈希并刷新 SHA256SUMS
    lines = []
    for key in ("prob", "mask", "unc", "meta"):
        p = OUT / NAMES[key][1]
        lines.append(f"{sha256_of(p)}  {p.name}")
    (OUT / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"\n[交付小件] {DELIV.relative_to(ROOT)}")
    DELIV.mkdir(parents=True, exist_ok=True)
    for n in (NAMES["mask"][1], NAMES["meta"][1], "SHA256SUMS.txt"):
        shutil.copyfile(OUT / n, DELIV / n)
        print(f"  {n}  {(DELIV / n).stat().st_size} B")
    print("\n完成：final 已发布（status=final，阈值 0.36）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
