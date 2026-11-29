# 成员 C 正式结果 v01

数据状态：`final`。空间基准：EPSG:32649；评估单元：`G000001` 至 `G003690` 共 3690 格。

## 核心结论

- 横州市 WorldPop 总人口估算：900774.26 人。
- 未过滤新增淹没面积：25.9731 km²；强度分级面积：24.7081 km²。
- 洪水概率加权受影响人口：1251.15 人。
- 原始候选设施 31 个；20 m 去重后 28 个；安全候选点 20 个。
- 基准方案选择 8 个点，等效需求覆盖率 96.30%，高风险覆盖率 96.25%。
- 未覆盖等效需求 27.47，加权平均道路旅行时间 8.59 分钟。
- 27 组参数敏感性均获得最优解；容量 500--1500 对本次覆盖率无影响，服务时间阈值是主要限制。
- 三种洪水情景共同入选的稳健核心点为 `OSM_AREA_1346188025` 和 `OSM_AREA_1514588365`。

## 文件说明

- `population_summary_final_v01.json`：WorldPop人口与受影响人口汇总。
- `exposure_summary_final_v01.json`：建筑、道路、设施及坡度汇总。
- `candidate_sites_screened_final_v01.csv`：去重后的28个候选点及安全筛选结果。
- `selected_sites.csv`：基准模型的候选点、是否入选、分配需求及利用率。
- `optimization_metrics.json`：基准选址核心指标。
- `baseline_comparison.csv`：随机、人口优先、风险优先和优化方案对比。
- `risk_weight_sensitivity.csv`：44组风险权重扰动。
- `sensitivity_analysis.csv`：27组站点数、时间、容量敏感性。
- `scenario_analysis.csv`、`scenario_selected_sites.csv`：三种洪水情景结果。

注意：建筑、道路和公共设施来自OSM，存在漏标；受影响建筑、道路、设施采用网格平均洪水概率代理。道路时间表示正常路网可通行条件下的基准，正式启用站点前必须核查道路封闭、设施安全和真实容量。
