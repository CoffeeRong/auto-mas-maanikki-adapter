# Changelog

## [0.1.0b5] - 2027-01-02

### 新增
- **快速定位与环境检查（含 MAS 游戏管理联动）**：托管配置新增「快速定位与环境检查」分组与 `GET /options/games` 动态下拉，支持按常见目录自动查找或指定 MAS「游戏管理」条目（直录目录或同级 `MaaNikki` 目录）一键填充安装路径，并提供「检查环境与实例」自检按钮；账号配置新增「重置今日运行次数」快捷按钮。
- **托管自动更新对接（三 1）**：新增独立可折叠「自动更新设置」分组与 [updater.py](src/maanikki_adapter/updater.py)，支持在自动代理启动前执行 `--check-update` / `--apply-update`（凭据加密存储且仅经环境变量传递），并在命中退出码 `10` 免费重拉前自动衔接更新应用。
- **`RunReport v2` 与结构化历史统计（三 3 / 一 2）**：`RunReport` 兼容 `schema_version` `1 / 2`（向旧版 MaaNikki 平滑兼容），托管日报头部新增跨账号耗体、产出、巨型陨星与耗时汇总；历史归档 `HistoryWrite.data` 写入符合宿主 `HistoryStatistic` 契约的结构化指标。
- **实时任务进度树（`LogAnalysis`）**：运行期解析 `/api/maa/state` 任务进度并实时推送至宿主 `publish_log_analysis`，终态结算自动收口（`complete` / `timeout` / `worker_error`）。
- **OBS 失败回放联动**：声明 `wants = ("obs.save_replay",)`，启用 OBS 回放插件时自动展示开关，异常或部分失败且非子会话 worker 时自动保存回放视频并附带进历史记录。
- **后台执行会话支持**：开放 `execution_session.target`（置于可折叠「运行环境与后台桌面」分区）并实现 `execution_session_check`，支持 Windows `child_session` / `local_user` 后台隔离运行。
- **通知降噪与巨型陨星提醒**：账号通知新增「仅出错时发送通知」与「发现巨型陨星时立即提醒」（附带 `🌟 巨型陨星提醒 | ` 标题前缀）。
- **超大失败截图自动压缩转码**：失败诊断截图超过 `2 MiB` 时使用 Pillow 渐进缩放并转码 JPEG，避免高清截图被直接丢弃。

### 优化与重构
- **页面编排与三语用户文案润色**：通过 `DeclarativeBlock` 与 `UiSection` 重新编排托管页 24 格布局与分组顺序，修复 `execution_session` / `target` 裸露英文，全面润色 `zh-CN` / `en-US` / `ja-JP` 三语词表（各 `109` 键严格对齐）。
- **模块解耦与 CI 巡检**：拆分独立 L3 模块 `reporting.py` 保持单向 DAG 并通过 `deslop-please --lang python` 零告警校验；`.github/workflows/compliance.yml` 增加每周定时合规巡检，CI/Release 测试补充 Pillow。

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
