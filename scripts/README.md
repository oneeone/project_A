# 脚本目录

- validate_project.py：检查目录、必要文件和关键冻结配置。
- audit_provided_archives.py：不解压审计三份主办方ZIP的完整性、数量、编号和样例格式。
- prepare_member_b_p0.py：获取横州市OSM边界，生成并验收B到A的空参考栅格、研究区掩膜、冻结1 km网格和空间契约压缩包。
- build_hengzhou_inputs.py：从Planetary Computer缓存并处理Sentinel-1/2和JRC，生成B到A正式六波段影像栈与永久水体。
- run_member_b_assessment.py：校验A的正式栅格、研究区掩膜和冻结网格，并生成B到C的CSV、GPKG和JSON交付。
- build_member_b_final_deliverables.py：按final_v01口径复算CC过滤、1 km强度分级、评估网格和强度图。
- build_member_b_road_deliverables.py：读取OSM/BBBike GeoPackage，将道路与过滤后淹没像元叠加，生成道路影响表、元数据和地图。

正式脚本必须从配置文件读取路径和参数，不得写死个人盘符。
