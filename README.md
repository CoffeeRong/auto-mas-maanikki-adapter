<!-- auto-mas:i18n {"display_name_i18n":{"zh-CN":"MaaNikki 专项适配插件","en-US":"MaaNikki Adapter Plugin","ja-JP":"MaaNikki 専用連携プラグイン"},"description_i18n":{"zh-CN":"将 MaaNikki 接入 AUTO-MAS 自动代理，实现每日任务轻松托管。","en-US":"Integrates MaaNikki with AUTO-MAS for effortless daily task automation.","ja-JP":"MaaNikki を AUTO-MAS の自動実行に連携し、デイリータスクを手軽に自動化します。"},"tags_i18n":{"zh-CN":["无限暖暖","专项适配"],"en-US":["Infinity Nikki","Script Adapter"],"ja-JP":["インフィニティニキ","専用連携"]}} -->

# auto-mas-maanikki-adapter

面向 [AUTO-MAS](https://github.com/AUTO-MAS-Project/AUTO-MAS) `5.10`（`auto-mas-core>=5.10.0b2,<5.11`）的 **[MaaNikki](https://github.com/architect9331/MaaNikki)** 专项适配插件，将 MaaNikki 接入 AUTO-MAS 调度队列、实时任务进度、日志记录、历史归档与通知推送。

## 适配与关联项目

本插件用于将 **MaaNikki** 接入 **AUTO-MAS** 统一调度，欢迎大家下载体验与使用：

- [MaaNikki](https://github.com/architect9331/MaaNikki) ![Pipeline](https://img.shields.io/badge/Pipeline-%23876f69?logo=paddypower&logoColor=%23FFFFFF) ![Python](https://img.shields.io/badge/Python-3776AB?logo=python&logoColor=white) ![TypeScript](https://img.shields.io/badge/TypeScript-8A2BE2?logo=typescript) ![Rust](https://img.shields.io/badge/Rust-000000?logo=rust&logoColor=white) ![license](https://img.shields.io/github/license/architect9331/MaaNikki) ![activity](https://img.shields.io/github/commit-activity/m/architect9331/MaaNikki?color=%23ff69b4) ![stars](https://img.shields.io/github/stars/architect9331/MaaNikki?style=social) [![mirrorc](https://raw.githubusercontent.com/MaaXYZ/MaaFramework/main/docs/static/mirrorc-zh.svg)](https://mirrorchyan.com/zh/projects?rid=MaaNikki&source=auto-mas-maanikki-adapter) [![website](https://img.shields.io/badge/https://maanikki.cn-%234285F4)](https://maanikki.cn)  
    《无限暖暖》(Infinity Nikki) 小助手。图像识别 + 模拟控制，覆盖前后台日常自动化、多目标收集与养成规划、搭配计算、大世界采集与路线编辑。由 MaaFramework 与 MXU 强力驱动！

- [AUTO-MAS](https://github.com/AUTO-MAS-Project/AUTO-MAS) ![Python](https://img.shields.io/badge/Python-3776AB?logo=python&logoColor=white) ![license](https://img.shields.io/github/license/AUTO-MAS-Project/AUTO-MAS) ![activity](https://img.shields.io/github/commit-activity/m/AUTO-MAS-Project/AUTO-MAS?color=%23ff69b4) ![stars](https://img.shields.io/github/stars/AUTO-MAS-Project/AUTO-MAS?style=social) [![mirrorc](https://raw.githubusercontent.com/MaaXYZ/MaaFramework/main/docs/static/mirrorc-zh.svg)](https://mirrorchyan.com/zh/projects?rid=AUTO-MAS&source=auto-mas-maanikki-adapter) [![website](https://img.shields.io/badge/https://doc.auto--mas.top-%234285F4)](https://doc.auto--mas.top)  
    多脚本多配置统一管理与自动化工具，你的脚本管家。内置 MaaFramework 组件，拓展脚本能力边界！

> - **MaaNikki**：[项目官网](https://maanikki.cn) · [GitHub Releases](https://github.com/architect9331/MaaNikki/releases) · [Mirror酱高速下载](https://mirrorchyan.com/zh/projects?rid=MaaNikki&source=auto-mas-maanikki-adapter) · QQ 交流群 `654174255`
> - **AUTO-MAS**：[官方文档](https://doc.auto-mas.top) · [GitHub Releases](https://github.com/AUTO-MAS-Project/AUTO-MAS/releases) · [Mirror酱高速下载](https://mirrorchyan.com/zh/projects?rid=AUTO-MAS&source=auto-mas-maanikki-adapter) · QQ 交流群 [957750551](https://qm.qq.com/q/bd9fISNoME)
>
> 欢迎大家下载使用，觉得好用的话欢迎给两个项目点个 ⭐ Star 支持！

## 功能特性

- **主仓零改动 & 纯声明式分层 UI**：仅依赖 `auto-mas-core>=5.10.0b2,<5.11` 公开 SDK 契约，零前端构建产物；通过 `DeclarativeBlock` 与可折叠 `UiSection` 编排「基础与运行设置」「快速定位与环境检查」「自动更新设置」「运行环境与后台桌面」，并提供动态实例下拉（`GET /options/instances`）与 MAS 游戏管理下拉（`GET /options/games`）。
- **严格黑箱边界**：仅消费 MaaNikki 公开契约（`--list-instances`、`--control-file`、`--run-report`、`--run-report-version 2`、`--check-update` / `--apply-update`、标准退出码 `0/2/1/10/130`、回环 `POST /api/system/stop-and-quit` + `X-Stop-Token` 以及 `/api/maa/state`、`/api/logs`），绝不偷读私有账本。
- **快速定位与环境检查**：支持从常见路径及 **MAS 游戏管理条目**（直录目录或同级 `MaaNikki` 目录）一键自动查找安装目录，并支持一键检查安装目录、版本兼容性与可用实例列表；账号页支持一键重置今日运行次数。
- **实时任务进度与结构化归档**：运行期间将 `/api/maa/state` 子任务进度实时推送到宿主 `LogAnalysis` 节点树；兼容 `RunReport v1 / v2`，向历史记录写入符合宿主 `HistoryStatistic` 契约的结构化统计指标，并在托管日报头部汇总耗体、产出、巨型陨星与总耗时。
- **托管自动更新闭环**：支持在自动代理启动前检查更新或自动无头更新 MaaNikki（凭据仅走环境变量，不写入命令行或日志），并在命中退出码 `10`（待重启更新）免费重拉前自动衔接更新应用。
- **失败诊断截图压缩 & OBS 失败回放联动**：失败或部分失败时自动附带最新最多 `4` 张诊断截图，单张超过 `2 MiB` 时通过 Pillow 自动缩放转码 JPEG；若宿主启用 OBS 失败回放插件，异常时自动保存回放视频并归档至历史记录。
- **后台执行会话支持**：实现 `execution_session_check`，支持在 Windows 子桌面会话或独立本地用户会话中隔离运行，减少对前台键鼠的干扰。
- **账号通知降噪与巨型陨星提醒**：支持按账号开启「仅出错时发送通知」与「发现巨型陨星时立即提醒」（附带 `🌟 巨型陨星提醒 | ` 醒目标题）。
- **额度闭环、钩子脚本与配置恢复**：支持东四区 `UTC+4` 每日运行上限、`remained_day` 自动扣减、账号级前/后置钩子脚本与托管级 `native` 原生配置备份/原子还原；不涉及切号（收窄为 `"native"`）。

## 前置要求

- **[AUTO-MAS](https://github.com/AUTO-MAS-Project/AUTO-MAS)**：`v5.10.0-beta.2` 及以上 5.10 系列（`auto-mas-core>=5.10.0b2,<5.11`），Python 3.12。
- **[MaaNikki](https://github.com/architect9331/MaaNikki)**：支持 `--list-instances`、`--autostart`、`--control-file`、`--run-report` 与 `POST /api/system/stop-and-quit` 公开契约的发行版本（托管自动更新与 `RunReport v2` 统计需配套新版 MaaNikki，旧版自动平滑兼容）。

## 快速上手

1. 在 AUTO-MAS **插件中心**搜索并安装 **MaaNikki 专项适配插件**（或安装本仓库 Release 中的 `.whl` 包）。
2. 新建 **MaaNikki** 类型托管，手动选择安装目录，或在「快速定位与环境检查」中选择查找来源（默认自动扫描或指定 MAS 游戏管理条目）后点击「自动查找安装目录」，再点「检查环境与实例」确认就绪。
3. 新建账号条目，在「绑定 MaaNikki 实例」下拉框中选择由 MaaNikki 自动枚举的实例（如 `全套日常`），按需配置剩余天数、每日运行上限、前/后置脚本与通知降噪即可加入队列运行。

## 常见问题与排障

- **提示「当前 MaaNikki 版本不支持或未正确实现公开自动化参数 `--list-instances` / `--control-file` / `--run-report`」**：说明当前所选目录中的 MaaNikki 版本过旧，请升级到支持公开自动化契约的最新版 MaaNikki 后重试。
- **提示「未在安装目录检测到 interface.json」**：请确认「MaaNikki 安装目录」指向包含 `MaaNikki.exe` 与 `interface.json` 的根目录，而非子目录。
- **提示「MaaNikki 中未找到实例「…」」**：可能是在 MaaNikki 中重命名或删除了对应实例，请在账号配置页重新打开「绑定 MaaNikki 实例」下拉框并保存。
- **失败通知中没有出现截图**：请确认托管设置已开启「通知附带失败截图」、本轮结果确实为 `failed` 或 `partial`（手动取消与成功不附带），且诊断目录中的截图非空（超 `2 MiB` 会在安装 Pillow 时自动压缩转码）。

## 分层架构

严格单向无环 DAG（零循环依赖，通过 `deslop-please --lang python` 检查）：

1. `contract.py`（L0）：哨兵常量、退出码映射与 `ControlInfo` / `RunReport v1&v2` / 无头更新契约严格解析校验。
2. `session.py` / `updater.py`（L1）：`MaaNikkiSession` 深模块、安装校验/探测、图片压缩、无头更新检查与应用。
3. `config.py` / `restore.py`（L2）：纯声明式配置模型（`DeclarativeBlock` / `UiSection` / `@trigger_field`）与托管级原生配置恢复池。
4. `reporting.py` / `tasks.py` / `api.py`（L3）：重试判定、日报/历史统计/`LogAnalysis` 节点与 OBS 回放装配、展开器与三模式执行器、`/options/instances` 与 `/options/games` 路由网关。
5. `plugin.py` → `__init__.py`（L4）：插件声明（含 `wants` 与 `execution_session_check`）及 `PLUGIN` 入口。

## 本地开发与测试

```powershell
# 运行单元测试（无宿主环境时自动使用 5.10.0b2+ 契约替身）
pytest -q

# 构建 sdist 与 wheel 并做严格元数据校验
uv build --sdist --wheel
uvx twine check --strict dist/*
```

## 开源许可

本项目采用 [GNU Affero General Public License v3.0 or later (AGPL-3.0-or-later)](LICENSE) 许可协议。
