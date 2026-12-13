# 景德镇阳光采购平台使用独立的 Chrome for Testing 窗口

#10 的现行读取组件见 [ADR 0004](0004-jingdezhen-sunshine-chrome-extension.md)。

旧版 `jdzy` 已在独立 Chrome 窗口中通过 Windows UI Automation 读取公告列表。本项目复用该站的 C# 读取逻辑，显式启动 Chrome for Testing 并创建临时配置，只操作和关闭本次启动的窗口。Windows 交付包携带现场验收通过的浏览器版本和读取组件，使部署机器可复现验收用的运行环境。[ADR 0001](0001-jingdezhen-sunshine-windows-uia.md) [#10 工单](../../.scratch/procurement-notice-collector/issues/10-jingdezhen-sunshine-collection.md)
