# 江西省政府采购网沿用独立 Chrome 窗口和 Windows UI Automation

江西省政府采购网的搜索入口对普通 HTTP 请求返回 412，沿用 ADR 0002 的独立 Chrome for Testing 窗口可正常加载公开列表，Windows UI Automation 已读到查询控件、标题和发布日期。该来源复用浏览器运行方式并适配本网站的区域、日期、结果行和翻页，交付验收以真实查询结果为准。 [ADR 0002](0002-jingdezhen-sunshine-chrome-for-testing.md)

实测有公告标题在无障碍树中呈现为文本。标题含「采购意向」时，按站点正常方式打开详情页面读取采购项目名称，以覆盖只在详情里列出采购内容的公告。其余公告按列表标题筛选，通过关键词初筛且列表没有详情链接时打开原公告取地址。详情读取和缺失字段的处理见 #11。 [#11 工单](../../.scratch/procurement-notice-collector/issues/11-jiangxi-procurement-intents.md)
