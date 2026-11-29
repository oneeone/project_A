# 冻结项变更记录

任何已冻结内容发生变化时，必须新增记录。

| 时间 | 修改人 | 冻结项 | 原版本 | 新版本 | 修改原因 | 受影响任务 | 需要重跑 |
|---|---|---|---|---|---|---|---|
| 2026-11-27 | A | 标签含义 | 暂定 newly_inundated_only | 核验后固定 newly_inundated_only | 146 patch 灾前光学对照：淹没像素灾前亮度 73.7 > 背景 63.5，仅 25.5% 灾前是暗水体 | B 的差集逻辑、C 的面积口径 | 否 |
| 2026-11-27 | A | 测试集 | 无清单 | provided_split_manifest_v03.json | 实测只有 5 片镶嵌，原“约 90 个连续块”是行内步长误读；改为 4x4 瓦片子块共 90 块 | 三人全部实验 | 是（首个实验即用 v03） |
| 2026-11-27 | A | 二值化阈值 | 未定 | 0.46（isotonic 校准后概率空间，仅 val 选定） | 校准后 val IoU 最高 0.8081；raw 空间最优 0.38 但概率语义不可解释；面积准则 0.34 在 test 上恶化到 +16.3%，不可跨区迁移 | B 的阈值敏感性分析、C 的 0.20 安全判定 | 否（首次冻结） |
| 2026-11-27 | A | 正式文件接口（model metadata 字段） | 仅满足校验器 15 项必填 | 补齐 contracts.md §2 的 10 项：input_channels / random_seed / validation_iou / validation_dice / area_relative_error / uncertainty_definition / source_image_dates / git_commit，evaluation 扩为 iou·dice·f1·precision·recall·area_abs_error_km2·area_rel_error·val 子块 | B 读 metadata 时拿不到验证指标与通道顺序，无法判断是否可直接复用 | 否（只增字段，已有字段含义不变；area_relative_error 取 test，另设 area_relative_error_split 标注） |

| 2026-11-28 | A | 交接一输入接口（文件名/波段/标度） | contracts.md §1 无版本名、未定义标度 | handoff1_b_to_a_input_spec.md v01：4 文件带 final_v01 后缀；6 波段（含原始 dB 备份）；SAR 按 1%/99% 分位映射到 uint8；第四通道固定 B08；NoData -9999/255 | 原接口无法确定横州推理输出尺寸与数值语义，B 按旧名交付会直接对不上 | B 的预处理与输入栈制作、A 的横州推理 | 否（首次冻结） |
| 2026-11-28 | A | metadata 字段（新增 verification） | 无自检记录 | 新增 verification 块：a_verifier.exit + b_contract（pass / skipped / 问题列表）+ checked_at，随四件套一起交付 | B 读 metadata 即可知道产物是否过了双道契约校验，不必自行猜测 | B 的输入验收与入库 | 否（只增字段） |
| 2026-11-29 | A | 研究区有效范围口径 | 参考栅格有效即视为研究区 | 必须读 `study_area_mask == 1`；`valid = 栈有效 ∩ 掩膜`，掩膜外一律 NoData | B 发现全 -9999 参考栅格被误用为掩膜（会出 97 万+ 区外假像元） | A 的推理与校验器、B 的强度分级、C 的评估网格 | 是（已按新口径重出 mock；真 candidate 直接按新口径出） |
| 2026-11-29 | A | 交接一输入接口（v03） | v02 | v03：交付清单补 study_area_mask/边界/GPKG；P1 改为 Git LFS 入库；复验增加 `--study-mask` 口径；记录 3690 格冻结编号与逐格窗口 | 同步 B 已于 11-28 冻结的空间契约，消除文档与代码不一致 | A 的推理、C 的联调 | 否（只改文档与校验口径） |
| 2026-11-29 | A | 结果表定稿（新增误差区间） | 三份 *_candidate_v01 | q1_final_metrics.csv / q2_final_ablation.csv / landcover_error_final.csv：指标列逐字段不变，新增 iou_ci_low/high 与 area_rel_err_ci_low/high（块分层自助法 5000 次），另出 area_error_ci_test.json | 第三天任务要求「完成面积误差区间」；论文需给不确定性而非单点 | B 的面积复核（点估计不变）、C 的强度分级（仍按 candidate 栅格）；final 栅格待 B 回执 | 否（仅新增列，无重算） |
| 2026-11-29 | A | 横州正式栅格（candidate → final） | hengzhou_candidate_v01（status=candidate） | hengzhou_final_v01（status=final）：三栅格字节级复制改名，阈值 0.36 不变、未重训未重推；metadata 新增 product / intensity.breaks（0.1162346884, 0.3774362353, 0.7457304164）/ coverage.post_filter / calibration.brier(0.0315)·ece(0.0165) / evaluation 95% 区间 / verification.b_receipt；1 px 源缺测保留并写入 nodata_note | B 验收回执：淹没 259,731 px = 25.9731 km²、mask=1 与 prob≥0.36 差异 0 px；要求 A 发布 final 并固化 Jenks 断点 | B 的强度与道路分析（断点以 final metadata 为准；总淹没面积仍报未过滤 25.9731 km²，CC 过滤后 24.7081 km² 仅用于强度分级）、C 的评估网格（数值不变） | 否（栅格与 candidate 字节一致） |

## 变更原则

禁止静默修改以下内容：

- CRS和参考栅格；
- 分辨率和网格大小；
- 标签含义；
- 测试集；
- 二值化阈值；
- 洪灾强度方法；
- 风险定义；
- 优化目标与约束；
- 正式文件接口。
