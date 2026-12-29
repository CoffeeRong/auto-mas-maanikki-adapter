<!-- auto-mas:i18n {"display_name_i18n":{"zh-CN":"MaaNikki 适配器","en-US":"MaaNikki Adapter","ja-JP":"MaaNikki アダプター"},"description_i18n":{"zh-CN":"通过 MaaNikki 公开 CLI 与本地控制契约接入 AUTO-MAS 自动代理（纯声明式 UI）。","en-US":"Integrates MaaNikki into AUTO-MAS via public CLI and local control contracts (declarative UI).","ja-JP":"公開 CLI とローカル制御契約を介して MaaNikki を AUTO-MAS に連携します（宣言的 UI）。"},"tags_i18n":{"zh-CN":["脚本适配","无限暖暖","声明式UI"],"en-US":["Script Adapter","Infinity Nikki","Declarative UI"],"ja-JP":["スクリプト連携","インフィニティニキ","宣言的UI"]}} -->

# auto-mas-maanikki-adapter

面向 [AUTO-MAS](https://github.com/AUTO-MAS-Project/AUTO-MAS) `5.10`（`auto-mas-core>=5.10.0b2,<5.11`）的 **[MaaNikki](https://github.com/architect9331/MaaNikki)** 专项适配插件，通过 MaaNikki 公开自动化契约接入 AUTO-MAS 调度队列、日志记录、历史归档与通知推送。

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
- **托管级原生配置备份与恢复**：在托管级 `native` 恢复池中备份与原子还原 `config/mxu-*.json`，上游 JSON 损坏时响亮报错。
- **不涉及切号**：账号配置收窄为 `"native"`（原生直控，兼容旧值 `"直控"`）。

## 前置要求

- **[AUTO-MAS](https://github.com/AUTO-MAS-Project/AUTO-MAS)**：`v5.10.0-beta.2` 及以上 5.10 系列（`auto-mas-core>=5.10.0b2,<5.11`），Python 3.12。
- **[MaaNikki](https://github.com/architect9331/MaaNikki)**：支持 `--list-instances`、`--autostart`、`--control-file`、`--run-report` 与 `POST /api/system/stop-and-quit` 公开契约的发行版本。

## 快速上手

1. 在 AUTO-MAS **插件中心**搜索并安装 **MaaNikki 适配器**（或安装本仓库 Release 中的 `.whl` 包）。
2. 新建 **MaaNikki** 类型托管，设置 MaaNikki 安装目录（包含 `MaaNikki.exe`）。
3. 新建账号条目，在「实例名称」下拉框中选择由 MaaNikki 自动枚举的实例（如 `全套日常`），按需配置剩余天数与通知选项即可加入队列运行。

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
