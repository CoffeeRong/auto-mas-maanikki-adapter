# Changelog

## [0.1.0b4] - 2026-12-31

### 新增
- **剩余天数与每日代理次数闭环**：托管配置新增 `proxy_times_limit`（每日代理次数上限，`0` 表示不限，按东四区 `UTC+4` 游戏日统计）；账号配置自动记录 `last_proxy_date` 与 `proxy_times` 并在列表标签中展示；`can_run_user` 同时校验启用状态、`remained_day != 0` 与当日代理次数未达上限；任务成功完成后自动累计当日次数，并在当日首次成功时对 `remained_day > 0` 自动减 `1`（不重复扣减同日多次运行，也不影响 `-1` 无限期限）。
- **失败诊断截图附带通知**：托管配置新增 `attach_failure_screenshots` 开关（默认开启）。当 `RunReport.outcome` 为 `failed` 或 `partial` 且报告提供 `diagnostics_dir` 时，自动选取最新最多 `4` 张图片（支持 `.png` / `.jpg` / `.jpeg` / `.webp`，单张上限 `2 MiB`），通过 `auto_mas_core.notify.NotificationImage` 同时附带进托管级任务报告与账号级通知（兼容 `auto-mas-core>=5.10.0b2,<5.11`）；空文件、超限文件、越界路径与读取失败均降级记告警而不阻塞通知。
- **前置契约自检与原生备份预览增强**：在自动代理启动前主动执行 `--list-instances` 契约自检并核对账号绑定实例是否存在；识别旧版 MaaNikki 不支持 `--list-instances` / `--control-file` / `--run-report` 时输出清晰的升级引导；安装目录缺失 `interface.json` 时记录非阻断提醒；`native` 备份预览新增 `instance_names` 字段（严格仅读取公开 `mxu*.json`，不接触任何私有账本）。
- **单账号任务前 / 任务后自定义钩子脚本**：参考 AUTO-MAS 通用账号模型，新增 `if_script_before_task` / `script_before_task` 与 `if_script_after_task` / `script_after_task` 配置（支持 `.py` / `.ps1` / `.bat` / `.cmd` / `.sh` / `.zsh` / `.js` / `.exe` 及带 shebang 的 POSIX 可执行脚本），通过 `ProcessRunner.run_process(..., kill_tree_on_cancel=True)` 在受取消保护下执行，输出脱敏后写入阶段日志与历史归档，任务中途取消时仍保证后置脚本成对执行一次。

### 工程与 CI
- 升级 `.github/workflows/ci.yml` 与 `.github/workflows/release.yml` 中的 GitHub Actions 至原生 Node 24 版本（`actions/checkout@v7`、`astral-sh/setup-uv@v10.4.2`、`actions/upload-artifact@v7`、`actions/download-artifact@v8`），消除 Node 20 deprecation 告警。
- 新增 `.github/workflows/compliance.yml`，构建 `.whl` 后自动调用 AUTO-MAS 官方可复用合规工作流 `AUTO-MAS-Project/AUTO-MAS/.github/workflows/plugin-compliance-reusable.yml@dev` 进行静态零执行扫描与隔离安装校验。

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
