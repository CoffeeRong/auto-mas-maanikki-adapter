# Changelog

## [0.1.0b3] - 2026-12-29

- 修复 AUTO-MAS 插件市场合规校验 `BASE-S03`：将 `auto-mas-core` 依赖约束从 `==5.10.0b4` 调整为 `>=5.10.0b2,<5.11`，对齐目标宿主版本并兼容 5.10 系列后续测试版与正式版。
- 修复 AUTO-MAS 插件市场合规校验 `BASE-S06`：移除对目标宿主 SDK `5.10.0b2` 未公开导出的 `auto_mas_core.UserConfigMode` 的运行期导入，改用 `Literal["native"]` 收窄 `MaaNikkiUserConfig.Info.mode`（兼容 `"native"`、`"直控"` 与 `5.10.0b4+` `StrEnum` 值）。

## [0.1.0b2] - 2026-12-29

- 新增随 wheel 打包的 MaaNikki 官方市场封面图标 `auto_mas_icon.png`（`384×384` 静态 RGBA PNG，196 KiB，符合 AUTO-MAS 插件索引 `icon.py` 规范）。

## [0.1.0b1] - 2026-12-29

- 对齐 AUTO-MAS `5.10.0b4`（`auto-mas-core==5.10.0b4`）插件契约并通过官方静态 + 动态合规校验。
- 实现 MaaNikki 公开自动化契约解析（`ControlInfo v1`、`RunReport v1`、`--list-instances`、退出码 `0/2/1/10/130`、`/api/maa/state`、`/api/logs`）。
- 实现基于 `ProcessManager` 与回环 `X-Stop-Token` 优雅停机的 `MaaNikkiSession` 深模块（支持注入确定性 `clock` / `sleep`）。
- 实现纯声明式配置模型：`@ui_visibility` 隐藏游戏绑定、执行会话及无用基类字段，收窄 `info.mode` 为 `Literal[UserConfigMode.DIRECT]`，动态实例下拉使用 `select(option_source="instances", depends_on={"configUid": "$uid"})` + `GET /options/instances`。
- 实现托管级 `native` 配置恢复池（`kind="script"`, `editor_scope="script"`, `editor_events=("enter", "save")`），原子 `.tmp -> rename` 还原并严格校验 JSON 完整性。
- 实现 `MaaNikkiExpander` 与三模式执行器：支持重启免费重拉 1 次、同因去重与部分失败策略；在 `finish()` 统一推送结构化代理结果报告（含摘要、巨型陨星高亮、未完成明细与手动取消通知），并支持账号级通知与新版 `LogRecord` 集合、历史归档。
- 附带 `py.typed`、`issue-report.json`（`version: 1`）及 `zh-CN` / `en-US` / `ja-JP` 三语词表。
