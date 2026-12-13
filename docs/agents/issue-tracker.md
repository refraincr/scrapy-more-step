# 本地 Markdown 工单

每个功能使用一个 `.scratch/<feature-slug>/` 目录。

- 规格文档保存在 `spec.md`。
- 每张实施工单单独保存在 `issues/<NN>-<slug>.md`，编号从 `01` 开始。
- 将 `Status:` 写在工单顶部附近，分诊取值见 `triage-labels.md`。
- 将评论和讨论记录追加到文件末尾的 `## Comments` 下。

技能要求发布工单或规格文档时，创建对应的 Markdown 文件，按需创建父目录。技能要求读取工单时，按给出的路径或工单编号定位文件。

## Wayfinder

- 在 `.scratch/<effort>/map.md` 记录笔记、已定事项和待澄清问题。
- 将子工单写入 `issues/<NN>-<slug>.md`，编号从 `01` 开始，正文写明问题。用 `Type:` 记录 `research`、`prototype`、`grilling` 或 `task`。
- 用 `Blocked by: NN, NN` 记录前置工单。前置工单全部标为 `resolved` 后才可领取。
- 按编号领取第一张开放、无阻塞且未被领取的子工单。开始前保存 `Status: claimed`。
- 完成后，将答案追加到 `## Answer` 下，保存 `Status: resolved`，并在 `map.md` 的已定事项中追加答案摘要及链接。
