# data

## ip2region_v4.xdb

- 用途：ProxyPool v3.2 地区查询第四降级（离线 IP 归属地，IPv4 城市级）。
- 来源：[lionsoul2014/ip2region](https://github.com/lionsoul2014/ip2region) 的 `data/ip2region_v4.xdb`（Apache-2.0 License）。
- 文件大小：约 10.6MB（11,123,858 字节）。
- 查询实现：`helper/ip2region.py`（纯 Python，无第三方依赖，全量加载 + 内存二分）。
- 更新方式：从上游仓库下载同名文件覆盖本文件即可；如路径变更，可在管理后台「实时配置 → 地区」修改 `REGION_XDB_PATH`。
- 关闭：`REGION_XDB_ENABLED=false`（地区查询将只使用在线服务商）。

> 本地自动生成的 `initial_admin_password.txt` 属于敏感文件，已被 `.gitignore` 忽略，不要提交。
