# 景德镇阳光采购平台的 Windows 采集

## 从源码运行

使用通过验收的 Chrome for Testing `145.0.7632.6`。保留浏览器目录内的所有文件，可将该目录放在仓库根目录并命名为 `browser`，也可从 PowerShell 指定浏览器路径，再启动桌面程序。

```powershell
$env:PROCUREMENT_SUNSHINE_BROWSER = 'D:\ChromeForTesting\chrome-win64\chrome.exe'
.\start.cmd
```

每次采集会创建独立的浏览器窗口和临时配置。窗口显示站点提示时，可以按提示操作，公告列表出现后采集会自动继续。

若现场对照发现 `releaseTime=30` 漏掉所选日期内的公告，可从同一个 PowerShell 启动桌面程序前设置 `PROCUREMENT_SUNSHINE_UNFILTERED`。将发现的漏项写入变量值。程序会记录该原因，从省略时间参数的第 1 页采集，并仍按所选发布日期范围筛选。

## 准备 Windows 交付目录

在 Windows 上运行以下命令。第一个路径为验收通过的 Chrome for Testing 完整目录，第二个路径为桌面程序的交付目录。命令在交付目录中编译 `sunshine_uia.exe`，并将浏览器完整复制到 `browser\`。

```powershell
uv run --locked python -m scripts.stage_sunshine 'D:\ChromeForTesting\chrome-win64' 'D:\Build\公告采集'
```

交付时保留 `sunshine_uia.exe`、`browser\` 和桌面程序的相对位置。

## 验收记录

2026-12-09 使用 Chrome for Testing `145.0.7632.6` 和交付目录中的 C# 读取组件，从桌面界面采集真实公告列表前两页。Excel 导出 34 条命中记录，核对了标题、发布日期、公告类型及详情超链接。用同版本浏览器打开了其中的 278139 号公告，详情标题与列表一致。

本地可见浏览器测试覆盖了「下一页」和两种无障碍树布局。固定输入测试覆盖了日期边界、缺失必需字段、重复页、末页总数核对、中断和其他来源继续采集。
