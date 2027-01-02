"""L4：MaaNikki AUTO-MAS 专项适配插件声明（兼容 auto-mas-core >=5.10.0b2,<5.11）。"""

from __future__ import annotations

import sys
from collections.abc import Callable

from auto_mas_core import (
    ExecutionSessionCheckReason,
    ScriptAdapterPlugin,
    ScriptEntry,
    ScriptTypeDecl,
    TaskMode,
    plugin_route,
)
from auto_mas_core.adapters.script import ExecutionSessionCheckContext
from auto_mas_core.host.models_schema import ComboBoxOut

from .api import fetch_game_options, fetch_instance_options
from .config import MaaNikkiConfig, MaaNikkiUserConfig
from .contract import SCRIPT_TYPE_KEY
from .restore import RESTORE_POOLS
from .tasks import MaaNikkiExpander


def execution_session_check(
    config: ScriptEntry,
    context: ExecutionSessionCheckContext,
) -> (
    ExecutionSessionCheckReason
    | Callable[[], ExecutionSessionCheckReason | None]
):
    """核对当前托管是否支持在 Windows 子桌面会话或独立本地用户会话中运行。"""
    if (
        sys.platform != "win32"
        or context.session.kind not in {"child_session", "local_user"}
        or not isinstance(config, MaaNikkiConfig)
        or config.info.install_dir is None
        or not config.info.install_dir.is_absolute()
    ):
        return "unsupported_config"
    exe_path = config.info.install_dir / config.info.exe_name

    def probe_install() -> ExecutionSessionCheckReason | None:
        try:
            return None if exe_path.is_file() else "unsupported_config"
        except OSError:
            return "unsupported_config"

    return probe_install


class MaaNikkiAdapterPlugin(ScriptAdapterPlugin):
    """基于 MaaNikki 公开契约与纯声明式 UI 的专项适配插件。"""

    wants = ("obs.save_replay",)
    script_type_key = SCRIPT_TYPE_KEY
    decl = ScriptTypeDecl(
        script_type=MaaNikkiConfig,
        user_type=MaaNikkiUserConfig,
        expander_class=MaaNikkiExpander,
        supported_modes=(
            TaskMode.AUTO_PROXY,
            TaskMode.SCRIPT_CONFIG,
            TaskMode.SCRIPT_VIEW,
        ),
        restore_pools=RESTORE_POOLS,
        execution_session_check=execution_session_check,
    )

    @plugin_route("/options/instances", methods=["GET"])
    async def list_instance_options(self, request: object) -> ComboBoxOut:
        """为账号配置 ``select(option_source="instances")`` 提供实时实例下拉选项。"""
        return await fetch_instance_options(request)  # type: ignore[arg-type]

    @plugin_route("/options/games", methods=["GET"])
    async def list_game_options(self, request: object) -> ComboBoxOut:
        """为托管配置 ``select(option_source="games")`` 提供 MAS 游戏管理条目选项。"""
        del request
        return await fetch_game_options()
