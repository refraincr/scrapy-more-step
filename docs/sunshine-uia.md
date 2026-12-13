# 景德镇阳光采购平台的 Windows 采集

## 从源码运行

使用已验收的 Chrome for Testing `145.0.7632.6`。将完整的浏览器目录复制到仓库根目录并命名为 `browser`，确认其中有 `chrome.exe`，然后双击 `start.cmd`。如果浏览器放在其他位置，可从同一个 PowerShell 指定浏览器路径并启动桌面程序。

```powershell
$env:PROCUREMENT_SUNSHINE_BROWSER = 'D:\ChromeForTesting\chrome-win64\chrome.exe'
.\start.cmd
```

每次采集会创建独立的浏览器窗口和临时配置。选择景德镇阳光采购平台时，桌面程序会自动加载 `sunshine_extension`，读取公告列表并操作「下一页」。窗口显示站点提示时，可以按提示操作，公告列表出现后采集会自动继续。[读取方案](adr/0004-jingdezhen-sunshine-chrome-extension.md)

若现场对照发现 `releaseTime=30` 漏掉所选日期内的公告，可从同一个 PowerShell 启动桌面程序前设置 `PROCUREMENT_SUNSHINE_UNFILTERED`。将发现的漏项写入变量值。程序会记录该原因，从省略时间参数的第 1 页采集，并仍按所选发布日期范围筛选。

## 准备 Windows 交付目录

在 Windows 上运行以下命令。第一个路径为验收通过的 Chrome for Testing 完整目录，第二个路径为桌面程序的交付目录。命令将浏览器复制到 `browser\`，将景德镇阳光采购平台的扩展复制到 `sunshine_extension\`，并为江西省政府采购网编译 `sunshine_uia.exe`。

```powershell
uv run --locked python -m scripts.stage_sunshine 'D:\ChromeForTesting\chrome-win64' 'D:\Build\公告采集'
```

交付时，`browser\`、`sunshine_extension\` 和 `sunshine_uia.exe` 与桌面程序放在同一层目录中。

## 验收记录

### Chrome 扩展

2026-12-09 从源码启动桌面程序，使用 Chrome for Testing `145.0.7632.6`，连续采集真实公告列表第 1 至 10 页。设置发布日期范围为 2025-01-01 至 2026-12-09，使用默认关键词，仅启用初筛。Excel 导出 37 条，核对了标题、发布日期、公告类型、详情超链接和去重结果，并打开其中一条详情核对标题。[详情示例](https://www.jdzygcg.com/notice/278154)

### 旧版 Windows UI Automation

2026-12-09 使用 Chrome for Testing `145.0.7632.6` 和交付目录中的 C# 读取组件，从桌面界面采集真实公告列表前两页。Excel 导出 34 条命中记录，核对了标题、发布日期、公告类型及详情超链接。用同版本浏览器打开了其中的 278139 号公告，详情标题与列表一致。

同日复测源码启动。通过 `start.cmd` 启动桌面程序，使用默认的 `browser\chrome.exe` 采集真实公告列表前两页。仅启用关键词初筛，Excel 导出 34 条命中记录，逐条核对了标题、发布日期、公告类型和详情超链接。

本地可见浏览器测试覆盖了「下一页」和两种无障碍树布局。固定输入测试覆盖了日期边界、缺失必需字段、重复页、末页总数核对、中断和其他来源继续采集。
