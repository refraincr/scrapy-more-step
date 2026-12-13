# 景德镇阳光采购平台由本地 Chrome 扩展读取公告列表

旧版 Windows UI Automation 在真实列表翻页期间曾读到不完整的无障碍树缓存。用 Playwright 启动或连接开启调试的 Chrome 验证时，窗口显示 405 页面。普通的独立 Chrome 窗口能打开公告搜索，临时加载的扩展能从已渲染的页面读取四项必需字段并操作「下一页」。

#10 随桌面程序交付本地扩展，由程序载入本次采集专用的 Chrome 窗口和临时配置。扩展只在景德镇阳光采购平台的公告搜索入口运行，通过本机回环地址把公告字段交给桌面程序。分页、筛选和导出按 #10 工单验收。这项决定替代 ADR 0001 对 #10 读取方式的约定，并更新 ADR 0002 中 #10 的交付组件。[ADR 0001](0001-jingdezhen-sunshine-windows-uia.md) [ADR 0002](0002-jingdezhen-sunshine-chrome-for-testing.md) [#10 工单](../../.scratch/procurement-notice-collector/issues/10-jingdezhen-sunshine-collection.md)
