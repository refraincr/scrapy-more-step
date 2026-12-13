---
name: "数智与设备采购公告采集"
description: "Windows 桌面版设计，围绕采集、逐页日志与 Excel 复核。"
colors:
  window: "#F1F4F3"
  surface: "#FCFDFB"
  inset: "#F5F7F6"
  ink: "#172B2B"
  muted: "#4C6360"
  border: "#CBD7D3"
  control-border: "#7C918B"
  primary: "#17625D"
  primary-hover: "#135550"
  primary-pressed: "#114844"
  tint: "#E5EFEB"
  disabled: "#EAF0EE"
  success-bg: "#E6F3E9"
  success-text: "#236042"
  warning-bg: "#FFF1DA"
  warning-text: "#805012"
  error-bg: "#FCEBEC"
  error-text: "#912D3D"
typography:
  window-title: { fontFamily: "Microsoft YaHei UI", fontSize: "18pt", fontWeight: 700 }
  dialog-title: { fontFamily: "Microsoft YaHei UI", fontSize: "17pt", fontWeight: 700 }
  section-title: { fontFamily: "Microsoft YaHei UI", fontSize: "12pt", fontWeight: 700 }
  body: { fontFamily: "Microsoft YaHei UI", fontSize: "10pt", fontWeight: 400 }
  hint: { fontFamily: "Microsoft YaHei UI", fontSize: "9pt", fontWeight: 400 }
  primary-action: { fontFamily: "Microsoft YaHei UI", fontSize: "10pt", fontWeight: 700 }
  task-status: { fontFamily: "Microsoft YaHei UI", fontSize: "9pt", fontWeight: 700 }
spacing:
  horizontal-action-gap: "6px"
  wrapped-action-gap: "5px"
  workspace-column-gap: "12px"
  workspace-row-gap: "10px"
  field-label-gap: "3px"
components:
  work-panel:
    backgroundColor: "{colors.surface}"
    padding: "10px 14px"
  result-panel:
    backgroundColor: "{colors.surface}"
    padding: "8px 12px"
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.surface}"
    typography: "{typography.primary-action}"
    padding: "6px 14px"
  button-secondary:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    padding: "5px 12px"
  button-footer:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    padding: "6px 12px"
  text-input:
    backgroundColor: "{colors.inset}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    padding: "4px 7px"
  page-input:
    backgroundColor: "{colors.inset}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    padding: "2px 7px"
  history-select:
    backgroundColor: "{colors.inset}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    padding: "3px 6px"
  checkbox:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    padding: "2px 0"
  text-area:
    backgroundColor: "{colors.inset}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    padding: "9px 10px"
  status-ready:
    backgroundColor: "{colors.disabled}"
    textColor: "{colors.muted}"
    typography: "{typography.task-status}"
    padding: "4px 9px"
  status-running:
    backgroundColor: "{colors.tint}"
    textColor: "{colors.primary}"
    typography: "{typography.task-status}"
    padding: "4px 9px"
  status-done:
    backgroundColor: "{colors.success-bg}"
    textColor: "{colors.success-text}"
    typography: "{typography.task-status}"
    padding: "4px 9px"
  status-warning:
    backgroundColor: "{colors.warning-bg}"
    textColor: "{colors.warning-text}"
    typography: "{typography.task-status}"
    padding: "4px 9px"
  status-error:
    backgroundColor: "{colors.error-bg}"
    textColor: "{colors.error-text}"
    typography: "{typography.task-status}"
    padding: "4px 9px"
  dialog-error:
    backgroundColor: "{colors.error-bg}"
    textColor: "{colors.error-text}"
    typography: "{typography.hint}"
    padding: "6px 8px"
---

# 数智与设备采购公告采集设计

## Overview

已确认的设计方向是「双栏采集工作台」。界面采用面向办公环境的浅色工作面和原生桌面控件，以清楚的对齐、留白和一致的交互反馈组织密集信息。主窗口及设置弹窗共用同一套视觉语言。

当前任务的状态与主要操作形成稳定的视觉锚点。操作权重随就绪、运行和结果可用等阶段变化。更新直接反映当前任务，动效只服务于必要的状态反馈。视觉内容以真实标签、输入项、日志和结果摘要为主。

适用于 Windows 上的 Tkinter/ttk 主窗口、模型设置和关键词设置。页面顺序和场景验收以[桌面主窗口简报](.impeccable/surfaces/procurement-collector-main-py.md)为准。下面的参数来自已实现的界面。

## Colors

以中性色为主，深蓝绿作为唯一的主强调色。

- 雾灰用于窗口底色，暖白用于工作面，深墨用于正文、控件标签和主要信息。
- 深蓝绿用于当前主动作、选中态和键盘焦点。主按钮的悬停和按下状态逐级加深。
- 输入框与日志使用浅灰绿凹面，分隔线和边界使用灰绿色，辅助信息使用深灰绿。
- 可操作控件使用对比度更高的灰绿色边框，选中和键盘焦点使用深蓝绿。
- 就绪使用中性灰绿，运行使用蓝绿色。成功使用绿色，提醒使用琥珀色，失败使用红色。保留文字状态。部分完成、中断或存在未完成判断时使用提醒色，结果摘要另行说明已保存的成果。

## Typography

沿用微软雅黑 UI（Microsoft YaHei UI）。窗口标题和弹窗标题形成最高层级，区块标题负责分组，正文、表单和日志共用常规字重。主按钮与任务状态使用粗体。页数右对齐，日期范围两端等宽。

## Layout

用一致的边缘对齐和间距区分输入、持续阅读的内容及操作区。横向空间充足时并列呈现相关区域。空间不足时按当前任务的优先顺序重排为单列，状态和主要操作保持可见，其他操作根据可用宽度换行。以控件文字能完整显示和键盘焦点可见为布局条件。

- 主窗口以 96 DPI 下的 1100×740 为默认尺寸、480×440 为最小尺寸，按 Tk 缩放换算，启动尺寸受屏幕尺寸限制。窗口边距为横向 20、纵向 14 个 Tk 像素。
- 双栏取决于工作区宽度。表单所需宽度至少为 3.7 英寸，再为日志预留 3.4 英寸，并计入横向栏间距。左栏按表单所需宽度排布，右栏使用剩余空间。
- 窄窗就绪时先显示配置，运行时先显示日志。顶栏与结果操作区固定，工作区可独立滚动。辅助按钮根据自身宽度换行。
- 设置弹窗内边距为横向 20、纵向 16 个 Tk 像素。关键词的两个编辑区在容器达到 5.5 英寸（96 DPI 下约 528 px）时并排，空间不足时纵排。设置错误随弹窗宽度换行。

## Elevation & Depth

采用平面工作区。窗口底色、工作面和浅色输入区形成层次，工作面用 1 个 Tk 像素的边框勾勒。设置弹窗沿用 Windows 窗口边界。

## Shapes

保留复选框、输入框、数字输入框、下拉框和按钮的原生桌面轮廓。工作区使用简洁的直线边界。控件和标签水平对齐，长文本可以换行时预留空间。

## Components

### 按钮

每个阶段用一个深蓝绿实底按钮突出主操作。次要按钮使用暖白底和控件边框，悬停切换至浅灰绿，按下使用运行底色，禁用使用中性灰绿。键盘焦点使用深蓝绿描边，深色主按钮用浅色焦点标记。

### 表单与弹窗

- 单行输入框、页数输入框和历史下拉框共享浅灰绿底和控件边框。焦点与选中文本使用深蓝绿，禁用时使用中性灰绿底。复选框选中时在深蓝绿方框中显示浅色勾号（✓），未选中时显示空方框。
- 页数输入框有键盘焦点时，滚轮调整页数。浏览窄窗配置时，经过未聚焦的页数输入框仍可滚动工作区。
- 模型设置遮蔽 API 密钥，并在保存选项旁说明凭据保存范围。设置失败显示可换行的浅红色提示，保存和取消保留在提示下方。关键词设置在编辑区标题旁显示条目数。

### 日志与结果

- 日志和关键词编辑区共用文本区底色、边框和选中样式，内容超出时显示滚动条。只读日志有内容时可通过 Tab 聚焦并用翻页键回看。回看时保留阅读位置，回到底部后随新日志继续更新。
- 固定顶栏的状态标签同时显示文字与语义色。结果区区分本次任务摘要与所选历史批次、排除轮次。历史工作簿用时间与短编号区分，显示值相同则增加时间精度和编号长度。

配色与控件样式定义在 [ui_theme.py](procurement_collector/ui_theme.py)，布局和交互定义在 [桌面入口](procurement_collector/__main__.py)。[设计预览数据](.impeccable/design.json)提供浏览器中的组件示意，原生窗口的样式和行为以 Tkinter 实现为准。

## Do's and Don'ts

- 每个阶段突出一个主操作，并以一致方式标记选中、聚焦、禁用和错误状态。
- 状态信息同时使用明确的文字和语义色，键盘操作时始终显示焦点。
- 使用对齐、留白和细分隔线组织内容。避免装饰性图形、重复卡片和与任务无关的动效。
