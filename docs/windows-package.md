# Windows 桌面交付

## 构建

在 64 位 Windows 上使用 64 位 Python 和 uv。准备完整的 Chrome for Testing `145.0.7632.6` Windows x64 目录。项目根目录已有 `browser\chrome.exe` 时可直接使用它。交付目录必须是一个新目录。

```powershell
uv run --locked --no-dev --with 'pyinstaller==6.22.0' python -m scripts.build_windows .\browser 'D:\Build\公告采集'
```

构建时使用 Windows .NET Framework 的 C# 编译器生成 UI Automation 读取组件。将整个交付目录压缩或复制给操作者，目录包含 `ProcurementCollector.exe`、`_internal\`、`browser\`、景德镇阳光采购平台的扩展和江西省政府采购网的读取组件。

## 双击运行

1. 先完整解压，再双击 `ProcurementCollector.exe`。交付目录包含 Python 运行时和程序依赖。中国政府采购网使用电脑上安装的 Microsoft Edge。打开结果需要系统已为 `.xlsx` 关联应用。
2. 勾选公告来源，为每站设置最大页数，填写发布日期范围并选择可写的输出目录。按需调整关键词设置和模型设置。
3. 点击「开始采集」，在运行日志查看站点、查询条件、页数和未完成原因。江西省政府采购网和景德镇阳光采购平台会打开独立的可见 Chrome 窗口。站点出现人工交互提示时，可按页面提示操作。
4. 采集完成或中断后，点击「打开结果」查看 Excel。关闭模型精筛时，结果标为「仅初筛」。开启模型精筛时，获得通过结论的公告进入「采集结果」，无模型结论的公告及原因进入「待复核」。
