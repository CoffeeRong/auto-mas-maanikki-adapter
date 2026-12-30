<!-- auto-mas:i18n {"display_name_i18n":{"zh-CN":"MaaNikki 专项适配插件","en-US":"MaaNikki Adapter Plugin","ja-JP":"MaaNikki 専用連携プラグイン"},"description_i18n":{"zh-CN":"将 MaaNikki 接入 AUTO-MAS 自动代理，实现每日任务轻松托管。","en-US":"Integrates MaaNikki with AUTO-MAS for effortless daily task automation.","ja-JP":"MaaNikki を AUTO-MAS の自動実行に連携し、デイリータスクを手軽に自動化します。"},"tags_i18n":{"zh-CN":["无限暖暖","专项适配"],"en-US":["Infinity Nikki","Script Adapter"],"ja-JP":["インフィニティニキ","専用連携"]}} -->

# auto-mas-maanikki-adapter

面向 [AUTO-MAS](https://github.com/AUTO-MAS-Project/AUTO-MAS) `5.10`（`auto-mas-core>=5.10.0b2,<5.11`）的 **[MaaNikki](https://github.com/architect9331/MaaNikki)** 专项适配插件，将 MaaNikki 接入 AUTO-MAS 调度队列、日志记录、历史归档与通知推送。

## 适配与关联项目

本插件用于将 **MaaNikki** 接入 **AUTO-MAS** 统一调度，欢迎大家下载体验与使用：

- [MaaNikki](https://github.com/architect9331/MaaNikki) ![Pipeline](https://img.shields.io/badge/Pipeline-%23876f69?logo=paddypower&logoColor=%23FFFFFF) ![Python](https://img.shields.io/badge/Python-3776AB?logo=python&logoColor=white) ![TypeScript](https://img.shields.io/badge/TypeScript-8A2BE2?logo=typescript) ![Rust](https://img.shields.io/badge/Rust-000000?logo=rust&logoColor=white) ![license](https://img.shields.io/github/license/architect9331/MaaNikki) ![activity](https://img.shields.io/github/commit-activity/m/architect9331/MaaNikki?color=%23ff69b4) ![stars](https://img.shields.io/github/stars/architect9331/MaaNikki?style=social) [![mirrorc](https://raw.githubusercontent.com/MaaXYZ/MaaFramework/main/docs/static/mirrorc-zh.svg)](https://mirrorchyan.com/zh/projects?rid=MaaNikki&source=auto-mas-maanikki-adapter) [![website](https://img.shields.io/badge/https://maanikki.cn-%234285F4)](https://maanikki.cn)  
    《无限暖暖》(Infinity Nikki) 小助手。图像识别 + 模拟控制，覆盖前后台日常自动化、多目标收集与养成规划、搭配计算、大世界采集与路线编辑。由 MaaFramework 与 MXU 强力驱动！

- [AUTO-MAS](https://github.com/AUTO-MAS-Project/AUTO-MAS) ![Python](https://img.shields.io/badge/Python-3776AB?logo=python&logoColor=white) ![license](https://img.shields.io/github/license/AUTO-MAS-Project/AUTO-MAS) ![activity](https://img.shields.io/github/commit-activity/m/AUTO-MAS-Project/AUTO-MAS?color=%23ff69b4) ![stars](https://img.shields.io/github/stars/AUTO-MAS-Project/AUTO-MAS?style=social) [![mirrorc](https://raw.githubusercontent.com/MaaXYZ/MaaFramework/main/docs/static/mirrorc-zh.svg)](https://mirrorchyan.com/zh/projects?rid=AUTO-MAS&source=auto-mas-maanikki-adapter) [![website](https://img.shields.io/badge/https://doc.auto--mas.top-%234285F4)](https://doc.auto-mas.top)  
    多脚本多配置统一管理与自动化工具，你的脚本管家。内置 MaaFramework 组件，拓展脚本能力边界！

> - **MaaNikki**：[项目官网](https://maanikki.cn) · [GitHub Releases](https://github.com/architect9331/MaaNikki/releases) · [Mirror酱高速下载](https://mirrorchyan.com/zh/projects?rid=MaaNikki&source=auto-mas-maanikki-adapter) · QQ 交流群 `654174255`
> - **AUTO-MAS**：[官方文档](https://doc.auto-mas.top) · [GitHub Releases](https://github.com/AUTO-MAS-Project/AUTO-MAS/releases) · [Mirror酱高速下载](https://mirrorchyan.com/zh/projects?rid=AUTO-MAS&source=auto-mas-maanikki-adapter) · QQ 交流群 [957750551](https://qm.qq.com/q/bd9fISNoME)
>
> 欢迎大家下载使用，觉得好用的话欢迎给两个项目点个 ⭐ Star 支持！

## 功能特性

- **主仓零改动 & 纯声明式 UI**：仅依赖 `auto-mas-core>=5.10.0b2,<5.11` 公开 SDK 契约，零前端构建产物，由宿主 `ConfigEditor.vue` 原生渲染配置页与动态实例下拉列表。
- **严格黑箱边界**：仅消费 MaaNikki 公开契约（`--list-instances`、`--control-file`、`--run-report`、标准退出码 `0/2/1/10/130`、回环 `POST /api/system/stop-and-quit` + `X-Stop-Token` 以及 `/api/maa/state`、`/api/logs`），绝不偷读私有账本。
- **完整调度与收尾**：支持托管级重试矩阵（重启更新不扣次、同类错误去重收口、部分失败策略可选）、卡死/总超时单看门狗、手动取消后受保护优雅停机与托管/账号双通道结构化通知。
- **额度与次数闭环**：支持托管级「每日代理次数上限」（东四区 `UTC+4` 游戏日，`0` 表示不限）与账号级 `remained_day` 自动扣减、当日次数累计及跨日自动重置。
- **失败诊断截图推送**：开启「通知附带失败诊断截图」后，当运行结果为 `failed` 或 `partial` 且报告包含 `diagnostics_dir` 时，自动将最新最多 `4` 张诊断截图（单张 ≤ `2 MiB`）附带进托管与账号双通道通知。
- **前置契约自检与备份预览**：自动代理前通过 `--list-instances` 校验 MaaNikki 契约与目标实例存在性，旧版不兼容时给出明确升级引导；托管级 `native` 备份预览同时展示配置文件名、版本、实例数量与实例名称列表。
- **账号级前 / 后置钩子脚本**：支持为单个账号配置任务前与任务后脚本（`.py` / `.ps1` / `.bat` / `.cmd` / `.sh` / `.zsh` / `.js` / `.exe`），受取消保护执行并将输出完整记录到阶段日志与历史归档；任务异常或取消时仍保证后置脚本成对执行一次。
- **托管级原生配置备份与恢复**：在托管级 `native` 恢复池中备份与原子还原 `config/mxu-*.json`，上游 JSON 损坏时响亮报错。
- **不涉及切号**：账号配置收窄为 `"native"`（原生直控，兼容旧值 `"直控"`）。

## 前置要求

- **[AUTO-MAS](https://github.com/AUTO-MAS-Project/AUTO-MAS)**：`v5.10.0-beta.2` 及以上 5.10 系列（`auto-mas-core>=5.10.0b2,<5.11`），Python 3.12。
- **[MaaNikki](https://github.com/architect9331/MaaNikki)**：支持 `--list-instances`、`--autostart`、`--control-file`、`--run-report` 与 `POST /api/system/stop-and-quit` 公开契约的发行版本。

## 快速上手

1. 在 AUTO-MAS **插件中心**搜索并安装 **MaaNikki 专项适配插件**（或安装本仓库 Release 中的 `.whl` 包）。
2. 新建 **MaaNikki** 类型托管，设置 MaaNikki 安装目录（包含 `MaaNikki.exe`）。
3. 新建账号条目，在「实例名称」下拉框中选择由 MaaNikki 自动枚举的实例（如 `全套日常`），按需配置剩余天数、每日代理上限、前/后置钩子脚本与通知选项即可加入队列运行。

## 常见问题与排障

- **提示「当前 MaaNikki 版本不支持或未正确实现公开自动化参数 `--list-instances` / `--control-file` / `--run-report`」**：说明当前所选目录中的 MaaNikki 版本过旧，请升级到支持公开自动化契约的最新版 MaaNikki 后重试。
- **提示「未在安装目录检测到 interface.json」**：请确认「MaaNikki 安装目录」指向包含 `MaaNikki.exe` 与 `interface.json` 的根目录，而非子目录。
- **提示「MaaNikki 中未找到实例「…」」**：可能是在 MaaNikki 中重命名或删除了对应实例，请在账号配置页重新打开「MaaNikki 实例」下拉框并保存。
- **失败通知中没有出现截图**：请确认托管设置已开启「通知附带失败诊断截图」、本轮结果确实为 `failed` 或 `partial`（手动取消与成功不附带），且诊断目录中的截图非空且单张不超过 `2 MiB`。

## 分层架构

严格 5 层单向无环 DAG：

1. `contract.py`（L0）：哨兵常量、退出码映射与冻结契约严格解析校验。
2. `session.py`（L1）：`MaaNikkiSession` 深模块、安装校验、实例枚举与 GUI 启动。
3. `config.py` / `restore.py`（L2）：纯声明式配置模型与托管级原生配置恢复池。
4. `tasks.py` / `api.py`（L3/L4）：展开器、自动代理/配置/查看执行器与 `/options/instances` 路由网关。
5. `plugin.py` → `__init__.py`（L4）：插件声明与 `PLUGIN` 入口。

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
