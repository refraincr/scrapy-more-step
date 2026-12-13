# 景德镇阳光采购平台通过 Windows UI Automation 读取列表

这是 #10 的旧版设计记录。现行读取方式见 [ADR 0004](0004-jingdezhen-sunshine-chrome-extension.md)。

程序用 Playwright 启动的 Edge 窗口访问该平台时曾收到 HTTP 405，操作者的日常浏览器当时可以正常访问。该来源采用可见浏览器窗口，通过 Windows UI Automation 读取已加载的公告列表和操作翻页，让采集沿用浏览器中的站点交互流程。浏览器必须能正常加载页面，并通过无障碍树提供导出所需字段。浏览器、配置和交付方式由 ADR 0002 约定。[ADR 0002](0002-jingdezhen-sunshine-chrome-for-testing.md) [#10 工单](../../.scratch/procurement-notice-collector/issues/10-jingdezhen-sunshine-collection.md)
