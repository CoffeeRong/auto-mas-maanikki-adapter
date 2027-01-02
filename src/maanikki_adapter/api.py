"""L3：插件私有 HTTP 网关（动态实例下拉 ``GET /options/instances`` 与游戏管理下拉 ``GET /options/games``）。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Protocol
from uuid import UUID

from auto_mas_core import Config
from auto_mas_core.host.models_schema import ComboBoxItem, ComboBoxOut
from auto_mas_core.utils import get_logger

from .config import (
    GAME_DISCOVERY_AUTO,
    MaaNikkiConfig,
    collect_game_entry_paths,
)
from .contract import LOGGER_NAME
from .session import SessionError, list_instances, validate_installation

logger = get_logger(LOGGER_NAME)

InstanceLister = Callable[..., Awaitable[tuple[str, ...]]]


class _QueryRequest(Protocol):
    """与 Starlette/FastAPI Request 兼容的最小查询接口。"""

    @property
    def query_params(self) -> object: ...


def _extract_target_uid(request: _QueryRequest) -> tuple[str, UUID]:
    params = request.query_params
    getter = getattr(params, "get", None)
    if not callable(getter):
        raise ValueError("请求缺少可读取的查询参数")
    for key in ("configUid", "script_id", "scriptId"):
        raw = getter(key)
        if isinstance(raw, str) and raw.strip():
            try:
                return key, UUID(raw.strip())
            except ValueError as exc:
                raise ValueError(f"{key} 不是合法 UUID: {raw!r}") from exc
    raise ValueError("缺少必填查询参数 configUid 或 script_id")


def resolve_script_exe_path(
    *,
    target_uid: UUID,
    script_registry: object | None = None,
) -> Path:
    """按账号 UUID 或托管 UUID 解析并校验对应的 MaaNikki 可执行文件路径。

    Args:
        target_uid: 账号配置 UUID（``configUid=$uid``）或托管配置 UUID。
        script_registry: 可选 ``ScriptConfig`` 集合替身（默认取宿主 ``Config.ScriptConfig``）。

    Returns:
        已确认存在的 MaaNikki 可执行文件路径。

    Raises:
        KeyError: 未找到匹配的 ``MaaNikkiConfig`` 或所属账号。
        SessionError: 安装目录或可执行文件无效。
    """
    registry = script_registry if script_registry is not None else Config.ScriptConfig
    direct = registry.get(target_uid)  # type: ignore[attr-defined]
    if isinstance(direct, MaaNikkiConfig):
        return validate_installation(
            install_dir=direct.info.install_dir,
            exe_name=direct.info.exe_name,
        )
    for entry in registry.values():  # type: ignore[attr-defined]
        if isinstance(entry, MaaNikkiConfig) and entry.users.get(target_uid) is not None:
            return validate_installation(
                install_dir=entry.info.install_dir,
                exe_name=entry.info.exe_name,
            )
    raise KeyError(f"未找到匹配的 MaaNikki 托管或账号配置: {target_uid}")


async def fetch_instance_options(
    request: _QueryRequest,
    *,
    script_registry: object | None = None,
    lister: InstanceLister | None = None,
) -> ComboBoxOut:
    """响应 ``GET /api/plugin/maanikki_adapter/options/instances``。

    Args:
        request: 宿主网关转发的 HTTP 请求（由 ``depends_on={"configUid": "$uid"}`` 携带账号 UID）。
        script_registry: 可选配置集合替身（供单测注入）。
        lister: 可选实例枚举协程（供单测注入）。

    Returns:
        标准 :class:`ComboBoxOut` 选项列表；校验或枚举失败时返回显式错误码与中文提示。
    """
    try:
        _param_name, target_uid = _extract_target_uid(request)
    except ValueError as exc:
        return ComboBoxOut(code=400, status="error", message=str(exc), data=[])

    try:
        exe_path = resolve_script_exe_path(
            target_uid=target_uid,
            script_registry=script_registry,
        )
    except KeyError as exc:
        return ComboBoxOut(code=404, status="error", message=str(exc), data=[])
    except SessionError as exc:
        return ComboBoxOut(code=400, status="error", message=str(exc), data=[])

    enum_fn = lister or list_instances
    try:
        names = await enum_fn(exe_path=exe_path)
    except SessionError as exc:
        logger.warning(f"枚举 MaaNikki 实例失败 ({target_uid}): {exc}")
        return ComboBoxOut(code=502, status="error", message=str(exc), data=[])

    return ComboBoxOut(
        data=[ComboBoxItem(label=name, value=name) for name in names]
    )


async def fetch_game_options(
    *,
    game_registry: object | None = None,
) -> ComboBoxOut:
    """响应 ``GET /api/plugin/maanikki_adapter/options/games``，列出 MAS 游戏管理条目。"""
    items: list[ComboBoxItem] = [
        ComboBoxItem(
            label="自动扫描常见目录与游戏管理",
            value=GAME_DISCOVERY_AUTO,
        )
    ]
    registry = (
        game_registry
        if game_registry is not None
        else getattr(Config, "GameConfig", None)
    )
    items_fn = getattr(registry, "items", None) if registry is not None else None
    if callable(items_fn):
        for uid, entry in items_fn():
            info = getattr(entry, "info", None)
            name = str(getattr(info, "name", "") or uid)
            paths = collect_game_entry_paths(entry)
            label = f"{name} ({paths[0]})" if paths else name
            items.append(ComboBoxItem(label=label, value=str(uid)))
    return ComboBoxOut(data=items)
