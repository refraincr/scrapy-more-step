# Docker 采购公告采集

在 `for_docker` 目录中执行下列命令。Docker Desktop 使用 Linux 容器，或使用已安装 Docker Compose 的 Linux 主机。

```powershell
cd D:\86157\Project\scrapy-more-step\for_docker
docker compose run --build --rm collector
```

首次运行会根据 `schema.sql` 初始化 MySQL。后续用 `docker compose run --rm collector` 手动执行一轮。每轮结束后采集容器退出，MySQL 继续运行。`docker compose stop mysql` 可停止数据库，数据留在 `procurement-collector-docker_mysql-data` 卷。MySQL 端口仅供 Compose 网络内使用。

本机配置在 `.env`。其他工作副本可复制 `.env.example` 为 `.env` 并自行填写两个 MySQL 密码。首次初始化时设置数据库、用户名和密码，已有数据卷会继续使用初始化时的账户信息。

## 采集设置

默认以中国时间采集截至当天的最近 30 天，每个查询最多 10 页。可在 `.env` 用 `COLLECT_START_DATE` 和 `COLLECT_END_DATE` 指定起止日期（`YYYY-MM-DD`），或用 `COLLECT_LOOKBACK_DAYS` 设置回看天数。日期范围包含首尾两日。

| `COLLECT_SOURCES` 取值 | 公告来源 |
| --- | --- |
| `heimao` | 黑猫电子招采 |
| `xindian` | 新点电子交易平台 |
| `intermediary` | 江西省网上中介服务超市 |
| `jiangxi_bidding` | 江西省机电设备招标有限公司 |
| `jiangxi_emall` | 江西省政府采购电子卖场 |

默认启用表中全部来源。用英文逗号分隔来源可缩小采集范围。中国政府采购网、景德镇阳光采购网和江西省政府采购网暂缓接入。

默认使用原项目随附的纳入关键词。可用 `COLLECT_KEYWORDS` 和 `COLLECT_EXCLUDED_PHRASES` 指定纳入关键词和排除短语，多个词条以顿号 `、` 分隔。默认只做关键词初筛。将 `COLLECT_MODEL_ENABLED` 设为 `true` 并填写 `COLLECT_MODEL_API_KEY` 可启用模型精筛，可选填模型服务地址和名称。

## 查询数据库

以下命令使用 `.env` 提供给 MySQL 容器的应用账户，由 MySQL 客户端提示输入 `MYSQL_PASSWORD`。

```powershell
docker compose exec mysql sh -c 'mysql -u "$MYSQL_USER" -p "$MYSQL_DATABASE"'
```

```sql
SELECT id, started_at, status, collected_count, review_count, failed_sources
FROM collection_runs ORDER BY id DESC LIMIT 10;

SELECT source, published, title, detail_url, screening_status, review_reason,
       procuring_party_names, detail_failure_reason
FROM notices ORDER BY published DESC, id DESC LIMIT 50;

SET @procuring_party = '某市规划局';
SELECT title, detail_url, procuring_party_names
FROM notices
WHERE JSON_CONTAINS(procuring_party_names, JSON_QUOTE(@procuring_party));
```

- `collection_runs` 每轮一条，记录发布日期范围、所选公告来源、采集状态、收录与待复核数量，以及失败来源。开始和结束时间以 UTC 存储。
- `notices` 保存各公告的最近一次入库结果，以公告来源和详情链接去重。重跑可以更新标题、发布日期、公告类型及筛选状态。数据库保留先前入库、本轮未返回的公告。
- 部分来源未完成时，本轮收到的有效结果也会入库，进程退出码为 `2`。完全完成为 `0`，中断后已取得的结果保存成功时为 `130`，配置或运行错误为 `1`。

- `procuring_party_names` 是按正文顺序保存的 JSON 数组。按任一采购方全称查询会返回同一条公告。重跑取得有效名单时替换旧名单，缺值或详情读取失败时保留已有名单。
- `detail_failure_reason` 记录该公告最近一次详情读取错误，成功读取正文时清空。批次末尾报告详情读取失败数。已有数据库会在启动时升级，随后可通过正常重跑补齐采购方。

Docker 版交付结果存于 MySQL。采集入口内部使用容器的临时目录复用现有结果格式，完成入库后会自动清理临时文件。
