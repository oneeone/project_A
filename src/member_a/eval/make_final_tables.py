"""第三天定稿：三张 final 表 + test 自助法误差区间（含面积相对误差）。

做三件事：
  1. 把 candidate 表原样定稿为 final 表（数值不改，只改文件名与状态）
  2. 对 test 集逐 patch 统计 tp/fp/fn，按 patch 分层 bootstrap 求
     IoU 与面积相对误差的 95% 置信区间（Q1 U-Net 集成 / Q2 early / Q2 dual）
  3. 给 early - dual 的 IoU 差异做配对 bootstrap，判断 0.0008 是否落在噪声内

复用 eval_unet / eval_fusion 的概率缓存与推理函数，保证与论文数字同口径：
  Q1  unet_ensemble3 : prob_cal 缓存，阈值 0.46
  Q2  fusion_early   : 现推理（权重后缀 v02），阈值 0.36
  Q2  fusion_dual    : fusion_probs_v02 缓存，阈值 0.42

用法：
    python -m src.member_a.eval.make_final_tables
产物：
    outputs/tables/q1_final_metrics.csv
    outputs/tables/q2_final_ablation.csv
    outputs/tables/landcover_error_final.csv
    outputs/tables/area_error_ci_test.json
"""

from __future__ import annotations

import argparse
import csv
import json

import numpy as np
import torch

from src.member_a.common import ROOT, list_patches, load_paths, read_label
from src.member_a.eval.eval_fusion import infer, load_models

TAB = ROOT / "outputs" / "tables"
PROB = ROOT / "成员A产出" / "04_栅格结果"
Q1_THR = 0.46
Q2_THR_EARLY = 0.36
Q2_THR_DUAL = 0.42
BOOT = 5000
RNG_SEED = 2026


def load_base() -> tuple[list[dict], dict]:
    """补全 patch 的 split / region / label / valid。"""
    with open(TAB / "provided_split_manifest_v03.json", encoding="utf-8") as f:
        meta = json.load(f)
    recs = list_patches(load_paths())
    split_of = {p["patch_id"]: p["split"] for p in meta["patches"]}
    region_of = {p["patch_id"]: p["region"] for p in meta["patches"]}
    for p in recs:
        p["split"] = split_of[p["patch_id"]]
        p["region"] = region_of[p["patch_id"]]
        lab = read_label(p["label"])
        p["label"] = lab
        p["valid"] = lab != 255
    return recs, meta


def patch_counts(prob: np.ndarray, rec: dict, thr: float) -> tuple[int, int, int, int]:
    """按 eval_fusion.scores 的口径统计单 patch 的 tp/fp/fn/tn。"""
    mask, pos, ok = prob >= thr, rec["label"] == 1, rec["valid"]
    tp = int((mask & pos & ok).sum())
    fp = int((mask & ~pos & ok).sum())
    fn = int((~mask & pos & ok).sum())
    tn = int((~mask & ~pos & ok).sum())
    return tp, fp, fn, tn


def agg(arr: np.ndarray) -> dict:
    """arr: (n, 4) 的 tp/fp/fn/tn，聚合为指标。"""
    tp, fp, fn, tn = arr.sum(axis=0)
    prec = tp / max(tp + fp, 1)
    rec = tp / max(tp + fn, 1)
    return {"iou": tp / max(tp + fp + fn, 1),
            "f1": 2 * prec * rec / max(prec + rec, 1e-9),
            "precision": prec, "recall": rec,
            "oa": (tp + tn) / max(tp + fp + fn + tn, 1),
            "pred_px": tp + fp, "true_px": tp + fn,
            "area_rel_err": ((tp + fp) - (tp + fn)) / max(tp + fn, 1)}


def boot(arr: np.ndarray, n_boot: int, rng: np.random.Generator) -> dict:
    """patch 分层 bootstrap：返回 IoU 与面积相对误差的 95% 区间。"""
    n = len(arr)
    io, err = np.empty(n_boot), np.empty(n_boot)
    for b in range(n_boot):
        idx = rng.integers(0, n, n)
        m = agg(arr[idx])
        io[b], err[b] = m["iou"], m["area_rel_err"]
    q = lambda v: (float(np.percentile(v, 2.5)), float(np.percentile(v, 97.5)))
    return {"iou": float(agg(arr)["iou"]),
            "area_rel_err": float(agg(arr)["area_rel_err"]),
            "iou_ci95": q(io), "area_rel_err_ci95": q(err)}


def paired_boot(a: np.ndarray, b: np.ndarray, n_boot: int,
                rng: np.random.Generator) -> dict:
    """配对 bootstrap：同一重采样下标下的 IoU(a) - IoU(b)。"""
    n = len(a)
    diff = np.empty(n_boot)
    for i in range(n_boot):
        idx = rng.integers(0, n, n)
        diff[i] = agg(a[idx])["iou"] - agg(b[idx])["iou"]
    lo, hi = np.percentile(diff, [2.5, 97.5])
    return {"diff_mean": float(diff.mean()), "diff_ci95": [float(lo), float(hi)],
            "p_le_zero": float((diff <= 0).mean())}


def write_table(name: str, rows: list[dict], ci_map: dict, ci_cols: list[str]) -> None:
    fields = list(rows[0])
    for c in ci_cols:
        if c not in fields:
            fields.append(c)
    for r in rows:
        key = (r.get("model", ""), r.get("criterion", ""),
               r.get("split", ""), r.get("region", "all"))
        for c in ci_cols:
            r[c] = ""
        if key in ci_map:
            for c, v in ci_map[key].items():
                r[c] = v
    with open(TAB / name, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    print(f"  写出 {name}（{len(rows)} 行）")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--boot", type=int, default=BOOT)
    args = ap.parse_args()
    rng = np.random.default_rng(RNG_SEED)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    recs, _ = load_base()
    test = [p for p in recs if p["split"] == "test"]
    by_split = {s: [p for p in recs if p["split"] == s] for s in ("val", "test")}
    pid = {p["patch_id"]: p for p in recs}
    print(f"val {len(by_split['val'])} / test {len(test)} / device {device}")

    # ---------- Q1：U-Net 集成（缓存 prob_cal，阈值 0.46） ----------
    q1 = {}
    for split in ("val", "test"):
        d = np.load(PROB / "unet_probs_v01" / f"{split}_probs.npz")
        pids, probs = d["patch_id"], d["prob_cal"]
        arr = np.array([patch_counts(probs[i], pid[int(k)], Q1_THR)
                        for i, k in enumerate(pids)], dtype=np.int64)
        for p, row in zip([pid[int(k)] for k in pids], arr):
            q1[p["patch_id"]] = row
        print(f"  Q1 {split}: 整体 IoU {agg(arr)['iou']:.4f} / "
              f"面积误差 {agg(arr)['area_rel_err'] * 100:+.2f}%")
    q1_all = np.stack([q1[p["patch_id"]] for p in by_split["test"]])
    q1_val = np.stack([q1[p["patch_id"]] for p in by_split["val"]])

    # ---------- Q2：early（现推理 v02，阈值 0.36；有缓存则复用） ----------
    cache = PROB / "fusion_probs_v02"
    q2 = {}
    models = None
    for split in ("val", "test"):
        cp = cache / f"{split}_probs_early.npz"
        recs_s = by_split[split]
        if cp.exists():
            d = np.load(cp)
            assert [int(k) for k in d["patch_id"]] == [p["patch_id"] for p in recs_s]
            pv = [d["prob"][i].astype(np.float32) for i in range(len(recs_s))]
            print(f"  early {split}: 复用缓存 {cp.name}")
        else:
            if models is None:
                models, encoder = load_models("early", device, "v02")
                print(f"  early 载入 {len(models)} 个种子（{encoder}）")
            pv, _ = infer(models, recs_s, device, "early")
            cache.mkdir(parents=True, exist_ok=True)
            np.savez_compressed(cp, patch_id=np.array([p["patch_id"] for p in recs_s]),
                                prob=np.stack(pv).astype(np.float16))
            print(f"  early {split}: 推理完成并缓存 {cp.name}")
        for p, pr in zip(recs_s, pv):
            q2[p["patch_id"]] = patch_counts(pr, p, Q2_THR_EARLY)
    q2_test = np.stack([q2[p["patch_id"]] for p in test])
    print(f"  Q2 early test: IoU {agg(q2_test)['iou']:.4f} / "
          f"面积误差 {agg(q2_test)['area_rel_err'] * 100:+.2f}%")

    # ---------- Q2：dual（缓存 v02，阈值 0.42） ----------
    d = np.load(PROB / "fusion_probs_v02" / "test_probs_dual.npz")
    q2d = {int(k): patch_counts(d["prob"][i].astype(np.float32), pid[int(k)], Q2_THR_DUAL)
           for i, k in enumerate(d["patch_id"])}
    q2d_test = np.stack([q2d[p["patch_id"]] for p in test])
    print(f"  Q2 dual  test: IoU {agg(q2d_test)['iou']:.4f} / "
          f"面积误差 {agg(q2d_test)['area_rel_err'] * 100:+.2f}%")

    # ---------- bootstrap（区间平移对齐表内点估计） ----------
    def ci_entry(b, ref_iou, ref_err):
        """自助分位数加上“表内点估计 - 重算点估计”的偏移，避免 float16 缓存造成末位漂移。"""
        di = [ref_iou + (v - b["iou"]) for v in b["iou_ci95"]]
        de = [ref_err + (v - b["area_rel_err"]) for v in b["area_rel_err_ci95"]]
        entry = {"iou_ci_low": f"{di[0]:.4f}", "iou_ci_high": f"{di[1]:.4f}",
                 "area_rel_err_ci_low": f"{de[0]:.4f}", "area_rel_err_ci_high": f"{de[1]:.4f}"}
        return entry, di, de

    def read_rows(name: str) -> list[dict]:
        with open(TAB / name, encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))

    q1_rows = read_rows("q1_baseline_metrics_candidate_v01.csv")
    q2_rows = read_rows("q2_ablation_candidate_v01.csv")
    idx1 = {(r["model"], r["split"], r["region"]): r for r in q1_rows}
    idx2 = {(r["model"], r["criterion"]): r for r in q2_rows}

    def report(tag, b, ref_iou, ref_err):
        entry, di, de = ci_entry(b, ref_iou, ref_err)
        print(f"  {tag}: IoU {ref_iou:.4f} [{di[0]:.4f}, {di[1]:.4f}]"
              f" | 面积误差 {ref_err * 100:+.2f}% [{de[0] * 100:+.2f}%, {de[1] * 100:+.2f}%]")
        return entry

    r1 = idx1[("unet_ensemble3", "test", "all")]
    b_q1 = boot(q1_all, args.boot, rng)
    e_q1 = report("Q1 test/all", b_q1, float(r1["iou"]), float(r1["area_rel_err"]))

    r2 = idx2[("fusion_early_3seed", "iou")]
    b_q2 = boot(q2_test, args.boot, rng)
    e_q2 = report("Q2 early test/all", b_q2, float(r2["iou"]), float(r2["area_rel_err"]))

    r2d = idx2[("fusion_dual_3seed", "iou")]
    b_q2d = boot(q2d_test, args.boot, rng)
    e_q2d = report("Q2 dual test/all", b_q2d, float(r2d["iou"]), float(r2d["area_rel_err"]))

    pair = paired_boot(q2_test, q2d_test, args.boot, rng)
    print(f"  early - dual: {pair['diff_mean']:+.4f} "
          f"[{pair['diff_ci95'][0]:+.4f}, {pair['diff_ci95'][1]:+.4f}]，"
          f"P(diff<=0)={pair['p_le_zero']:.3f}")
    pair_q1 = paired_boot(q2_test, q1_all, args.boot, rng)
    print(f"  early - Q1 unet: {pair_q1['diff_mean']:+.4f} "
          f"[{pair_q1['diff_ci95'][0]:+.4f}, {pair_q1['diff_ci95'][1]:+.4f}]，"
          f"P(diff<=0)={pair_q1['p_le_zero']:.3f}")

    # ---------- 写三张 final 表 ----------
    ci_cols = ["iou_ci_low", "iou_ci_high", "area_rel_err_ci_low", "area_rel_err_ci_high"]
    ci_map = {("unet_ensemble3", "", "test", "all"): e_q1}
    # 分区/验证集区间：按 manifest 的 split×region 子集重采样
    for split in ("val", "test"):
        for region in ("all", "west", "east"):
            if (split, region) == ("test", "all"):
                continue
            rr = idx1[("unet_ensemble3", split, region)]
            sub = [p for p in by_split[split]
                   if region == "all" or p["region"] == region]
            arr = np.stack([q1[p["patch_id"]] for p in sub])
            ci_map[("unet_ensemble3", "", split, region)] = report(
                f"Q1 {split}/{region}", boot(arr, args.boot, rng),
                float(rr["iou"]), float(rr["area_rel_err"]))
    write_table("q1_final_metrics.csv", q1_rows, ci_map, ci_cols)

    ci_map = {("fusion_early_3seed", "iou", "test", "all"): e_q2,
              ("fusion_dual_3seed", "iou", "test", "all"): e_q2d}
    write_table("q2_final_ablation.csv", q2_rows, ci_map, ci_cols)

    lc_rows = read_rows("landcover_error_candidate_v01.csv")
    write_table("landcover_error_final.csv", lc_rows, {}, [])

    # ---------- CI 明细 JSON ----------
    meta = json.load(open(ROOT / "outputs" / "deliverables" / "hengzhou_candidate_v01"
                          / "hengzhou_flood_model_metadata_candidate_v01.json", encoding="utf-8"))
    area = float(meta["coverage"]["pred_area_km2"])
    _, di1, de1 = ci_entry(b_q1, float(r1["iou"]), float(r1["area_rel_err"]))
    _, di2, de2 = ci_entry(b_q2, float(r2["iou"]), float(r2["area_rel_err"]))
    _, di2d, de2d = ci_entry(b_q2d, float(r2d["iou"]), float(r2d["area_rel_err"]))
    lo, hi = de2
    summary = {
        "method": f"patch-level bootstrap, {args.boot} resamples, rng {RNG_SEED}, 2.5/97.5 pct",
        "n_patches": {"val": len(by_split["val"]), "test": len(test)},
        "config": {"q1_model": "unet_ensemble3", "q1_thr": Q1_THR, "q1_prob": "prob_cal",
                   "q2_model": "fusion_early_3seed", "q2_thr": Q2_THR_EARLY,
                   "q2_dual_thr": Q2_THR_DUAL, "weight_suffix": "v02"},
        "q1_test_all": {"iou": float(r1["iou"]),
                        "iou_ci95": [round(v, 4) for v in di1],
                        "area_rel_err": float(r1["area_rel_err"]),
                        "area_rel_err_ci95": [round(v, 4) for v in de1]},
        "q2_early_test_all": {"iou": float(r2["iou"]),
                              "iou_ci95": [round(v, 4) for v in di2],
                              "area_rel_err": float(r2["area_rel_err"]),
                              "area_rel_err_ci95": [round(v, 4) for v in de2]},
        "q2_dual_test_all": {"iou": float(r2d["iou"]),
                             "iou_ci95": [round(v, 4) for v in di2d],
                             "area_rel_err": float(r2d["area_rel_err"]),
                             "area_rel_err_ci95": [round(v, 4) for v in de2d]},
        "paired_early_minus_dual": {k: (round(v, 4) if isinstance(v, float) else v)
                                    for k, v in pair.items()},
        "paired_early_minus_unet": {k: (round(v, 4) if isinstance(v, float) else v)
                                    for k, v in pair_q1.items()},
        "product_scale": {"pred_area_km2": area,
                          "truth_area_km2_range_ci95": [round(area / (1 + hi), 2),
                                                        round(area / (1 + lo), 2)],
                          "note": "由 pred = truth*(1+rel_err) 反推：truth = pred/(1+rel_err)，区间按 test 集相对误差 95% CI 换算，仅作量级参考"},
    }
    with open(TAB / "area_error_ci_test.json", "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    print("\n区间汇总：")
    for k in ("q1_test_all", "q2_early_test_all", "q2_dual_test_all"):
        s = summary[k]
        print(f"  {k:<20} IoU {s['iou']:.4f} {s['iou_ci95']}  "
              f"面积误差 {s['area_rel_err'] * 100:+.2f}% {[round(v * 100, 2) for v in s['area_rel_err_ci95']]}")
    print(f"  产品面积 {area:.3f} km²（预测） → 真值区间 "
          f"{summary['product_scale']['truth_area_km2_range_ci95']} km²")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
