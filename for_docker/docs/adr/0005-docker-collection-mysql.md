# Docker 采集结果由独立的 MySQL 保存

Docker 版通过 Compose 运行独立 MySQL，应用每次手动执行一个采集批次。公告按公告来源和详情链接累计去重，批次另行记录完成情况，让操作者查询历史公告并定位部分来源的失败。SQLite 也适合单容器执行，采用 MySQL 是为了满足已确认的数据库要求。

Docker 入口复用现有的采集与筛选代码，从容器内的临时工作簿取得收录公告和待复核公告，并在同一事务中保存公告与批次的最终状态。这样可以沿用现有筛选规则而保留 Windows 代码的现有接口。中国政府采购网、景德镇阳光采购网和江西省政府采购网暂缓接入 Docker，桌面版继续适用原有公告来源的决定。

江西省政府采购电子卖场在默认 Linux OpenSSL 握手下返回旧版 TLS 连接错误。Docker 入口仅为该站点的公开列表和竞价公告详情请求启用旧服务器初次握手兼容，保留证书和主机名验证，并关闭 TLS 重协商及 HTTP 重定向。 [Python SSL 文档](https://docs.python.org/3.12/library/ssl.html#ssl.OP_LEGACY_SERVER_CONNECT)
