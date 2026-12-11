# Windows 桌面交付

## 构建

在 64 位 Windows 上使用 64 位 Python 和 uv。准备完整的 Chrome for Testing `145.0.7632.6` Windows x64 目录。项目根目录已有 `browser\chrome.exe` 时可直接使用它。交付目录必须是一个新目录。

构建验收版本前，检出已纳入 #02–#11 前置改动的源码，其中 #10 需要 Chrome 扩展版本。#12 验收包使用 2026-12-10 的工作区构建，包含当时尚未提交的关键词设置及站点适配改动。构建脚本会检查景德镇阳光采购平台扩展是否已随包暂存。详见 [#12 验收记录](../.scratch/procurement-notice-collector/issues/12-windows-package-acceptance.md)。

```powershell
uv run --locked --no-dev --with 'pyinstaller==6.22.0' python -m scripts.build_windows .\browser 'D:\Build\公告采集'
```

构建时使用 Windows .NET Framework 的 C# 编译器生成 UI Automation 读取组件。将整个交付目录压缩或复制给操作者，目录包含 `ProcurementCollector.exe`、`_internal\`、`browser\`、景德镇阳光采购平台的扩展和江西省政府采购网的读取组件。

## 双击运行

1. 先完整解压，再双击 `ProcurementCollector.exe`。交付目录包含 Python 运行时和程序依赖。中国政府采购网使用电脑上安装的 Microsoft Edge。查看 Excel 工作簿需要系统已为 `.xlsx` 关联应用。
2. 勾选公告来源，为每站设置最大页数，填写发布日期范围并选择可写的输出目录。按需调整关键词设置。
3. 点击「开始采集」。采集阶段仅执行关键词初筛，在运行日志查看站点、查询条件、页数和未完成原因。江西省政府采购网和景德镇阳光采购平台会打开独立的可见 Chrome 窗口。站点出现人工交互提示时，可按页面提示操作。
4. 采集完成或中断且已保存初筛结果后，在「采集批次」中选择批次，点击「打开初筛」查看 Excel 工作簿。
5. 如需进一步筛选，在「模型设置」中填写服务地址、模型名称和 API 密钥并保存，再点击「智能排除」，对所选批次单独运行筛选。
6. 智能排除完成后，在「排除轮次」中选择轮次。点击「打开排除」查看模型判定明确超出收录范围的公告，点击「打开精筛」查看保留的公告。模型无法判定的公告仍保留在精筛结果中。
