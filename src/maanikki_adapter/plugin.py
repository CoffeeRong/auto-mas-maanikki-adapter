"""L4：MaaNikki AUTO-MAS 专项适配插件声明（兼容 auto-mas-core >=5.10.0b2,<5.11）。"""

from __future__ import annotations

from auto_mas_core import ScriptAdapterPlugin, ScriptTypeDecl, TaskMode, plugin_route
from auto_mas_core.host.models_schema import ComboBoxOut

from .api import fetch_instance_options
from .config import MaaNikkiConfig, MaaNikkiUserConfig
from .contract import SCRIPT_TYPE_KEY
from .restore import RESTORE_POOLS
from .tasks import MaaNikkiExpander


class MaaNikkiAdapterPlugin(ScriptAdapterPlugin):
    """基于 MaaNikki 公开契约与纯声明式 UI 的专项适配插件。"""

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
    )

    @plugin_route("/options/instances", methods=["GET"])
    async def list_instance_options(self, request: object) -> ComboBoxOut:
        """为账号配置 ``select(option_source="instances")`` 提供实时实例下拉选项。"""
        return await fetch_instance_options(request)  # type: ignore[arg-type]
