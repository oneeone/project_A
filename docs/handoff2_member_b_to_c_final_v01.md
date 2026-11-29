# B → C 交接：横州评估网格 final v01

## 1. 权威版本

- `version = final_v01`
- `data_status = final`
- A侧发布包：`hengzhou_final_v01.zip`
- 发布包SHA-256：`8fc579463452612e3b5c7e6e1e9d5bf541c49103b7e1418d25350c7d3a9af6e3`
- probability栅格SHA-256前缀：`7e459ab8`
- mask栅格SHA-256前缀：`e4e8d8ef`
- 二值化阈值：`0.36`

A侧已确认final三栅格与candidate逐字节一致，因此评估网格的数值无需重算，
但C侧必须引用`final_v01`，不得继续标记为candidate。

## 2. C侧输入

- `outputs/tables/assessment_grid_final_v01.csv`
- `outputs/tables/assessment_metadata_final_v01.json`
- `outputs/tables/flood_summary_final_v01.json`
- `outputs/tables/intensity_thresholds_final_v01.json`
- `outputs/tables/hengzhou_road_impact_summary_final_v01.csv`
- `outputs/tables/hengzhou_road_impact_metadata_final_v01.json`

评估网格共3690行，沿用冻结编号`G000001`至`G003690`。其中
`data_status = final`，`version = final_v01`。

修订说明：3690格中有2176格在CC过滤后无新增淹没，另有1514格至少含
1个过滤后淹没像元。为保持C侧四级接口兼容，`intensity_class`字段不改；
新增`flood_status`与`intensity_display_class`。制图、网格数量统计和文字
表述必须使用`intensity_display_class`，不得把`no_flood`网格计入“一般”。

## 3. 面积与强度口径

- 未过滤新增淹没：259731 px = 25.9731 km²。
- 强度分级输入：8邻域连通域不少于10 px。
- 过滤后强度统计：247081 px = 24.7081 km²。
- 过滤保留比例：95.13%。
- 总新增淹没面积仍统一报告未过滤值25.9731 km²。
- 新增淹没标签已扣除JRC occurrence不低于90%的永久水体，C侧不得再次扣减。
- 研究区内保留1 px源影像缺测，不作填补。

强度分数为新增淹没面积和淹没比例分别稳健标准化后的等权和。四级Jenks断点为：

1. `0.1162346884`
2. `0.3774362353`
3. `0.7457304164`

仅统计有淹没网格时，一般、较强、强和极强分别为514、471、252和277格；
四级对应面积仍为1.0626、3.9679、4.9986和14.6790 km²。

## 4. C侧使用要求

风险计算必须直接按`grid_id`连接`assessment_grid_final_v01.csv`，不得重新生成
网格编号或重算强度等级。人口、建筑、道路、设施和可达性字段由C侧追加；
洪水危险性字段、强度等级、`data_status`与`version`不得覆盖。
若风险模型读取`intensity_class`，必须先用`flood_status`屏蔽无淹没网格，
或直接读取`intensity_display_class`。

道路表为B侧对OSM/BBBike道路中心线与过滤后淹没斑块的叠加结果，共
16行（4类道路×4级强度）。`cut_segments`表示模型识别的连续相交片段，
只能解释为潜在中断，不能当作实测封路。若C侧采用自己的道路暴露数据，
应保留该口径差异并避免把两套道路长度直接相加。

若论文或程序同时展示总淹没面积和强度分级面积，必须明确写为：

> 面积25.9731 km²，强度分级基于CC过滤后24.7081 km²。

## 5. 论文图件与图注

- `outputs/maps/hengzhou_intensity_map_final_v01.png` / `.pdf`
  - 图注：过滤后新增淹没在少数高强度网格内集中，强与极强等级合计占过滤后面积的79.64%。
- `outputs/maps/hengzhou_road_impact_map_final_v01.png` / `.pdf`
  - 图注：模型识别出2.7661 km道路与过滤后淹没斑块相交，应将这些片段作为现场通行核查的优先位置。
