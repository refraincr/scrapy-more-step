# Windows 桌面交付

## 构建

在 64 位 Windows 上使用 64 位 Python 和 uv。准备完整的 Chrome for Testing `145.0.7632.6` Windows x64 目录。项目根目录已有 `browser\chrome.exe` 时可直接使用它。

构建前，检出已纳入 #02–#11 前置改动的源码，其中 #10 需要 Chrome 扩展版本。构建脚本会检查景德镇阳光采购平台扩展是否已随包暂存。

```powershell
uv run --locked --no-dev --with 'pyinstaller==6.22.0' python -m scripts.build_windows .\browser
```

默认在项目根目录的 `release` 下生成新的交付目录，例如 `release\ProcurementCollector-Windows-x64-20261210-153000`。同名目录或 ZIP 已存在时，目录名会追加 `-2`、`-3` 等序号。可以在命令末尾显式指定交付目录，该目录须尚未创建，且位于 Chrome for Testing 目录之外。

构建时使用 Windows .NET Framework 的 C# 编译器生成 UI Automation 读取组件。交付目录包含 `ProcurementCollector.exe`、`_internal\`、`browser\`、景德镇阳光采购平台的扩展和江西省政府采购网的读取组件。

需要分发时，可复制整个交付目录，或用实际目录名在其旁边生成同名 ZIP。

```powershell
$package = '.\release\ProcurementCollector-Windows-x64-20261210-153000'
Compress-Archive -LiteralPath $package -DestinationPath "$package.zip"
```

## 验收记录

在对应提交的干净工作树中运行带 `--acceptance` 的构建，并使用工作树之外的 Chrome for Testing 路径。脚本在构建前后检查 Git 状态，并在包内的 `source-revision.txt` 记录完整提交 SHA。

```powershell
$chrome = 'C:\path\to\chrome-win64'
$package = '.\release\ProcurementCollector-Windows-x64-acceptance'
uv run --locked --no-dev --with 'pyinstaller==6.22.0' python -m scripts.build_windows --acceptance $chrome $package
if ($LASTEXITCODE -ne 0) { throw '验收包构建失败' }
$zip = "$package.zip"
Compress-Archive -LiteralPath $package -DestinationPath $zip -ErrorAction Stop
$revision = (Get-Content -LiteralPath (Join-Path $package 'source-revision.txt') -Raw).Trim()
$zipHash = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash
"源代码提交 $revision"
"ZIP SHA-256 $zipHash"
```

将命令输出的提交 SHA 和 ZIP SHA-256 连同 ZIP 文件名写入本次验收记录。2026-12-10 的 #12 验收包使用当时的工作区构建，包含尚未提交的关键词设置和站点适配改动。[#12 验收记录](../.scratch/procurement-notice-collector/issues/12-windows-package-acceptance.md)

## Git 检查

在 Git for Windows 中运行 `git config --local core.hooksPath .githooks` 启用本地提交检查。GitHub Actions 在推送和拉取请求时运行同一项检查，并运行单元测试与严格类型检查。

## 双击运行

1. 先完整解压，再双击 `ProcurementCollector.exe`。交付目录包含 Python 运行时、程序依赖和 Chrome for Testing。查看 Excel 工作簿需要系统已为 `.xlsx` 关联应用。
2. 勾选公告来源，为每站设置最大页数，填写发布日期范围并选择可写的输出目录。按需调整关键词设置。
3. 点击「开始采集」。采集阶段仅执行关键词初筛，在运行日志查看站点、查询条件、页数和未完成原因。中国政府采购网、江西省政府采购网和景德镇阳光采购平台均使用随包提供的 Chrome for Testing 打开独立的可见窗口。江西省政府采购网由程序自动等待查询结果和详情。景德镇阳光采购平台出现人工交互提示时，可按页面提示操作。
4. 采集完成或中断且已保存初筛结果后，在「采集批次」中选择批次，点击「打开初筛」查看 Excel 工作簿。
5. 如需进一步筛选，在「模型设置」中填写服务地址、模型名称和 API 密钥并保存，再点击「智能排除」，对所选批次单独运行筛选。
6. 智能排除完成后，在「排除轮次」中选择轮次。点击「打开排除」查看模型判定明确超出收录范围的公告，点击「打开精筛」查看保留的公告。模型无法判定的公告仍保留在精筛结果中。
