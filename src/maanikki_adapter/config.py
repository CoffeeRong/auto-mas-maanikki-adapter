"""L2：MaaNikki 纯声明式配置模型（兼容 AUTO-MAS >=5.10.0b2,<5.11）。"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, ClassVar, Literal
from uuid import UUID

from auto_mas_core import (
    Config,
    ConfigCollection,
    ConfigGroup,
    DeclarativeBlock,
    FilePath,
    FolderPath,
    Plugin,
    PluginError,
    ScriptEntry,
    TagItem,
    Trigger,
    UiSection,
    UiVisibility,
    UserEntry,
    collection,
    encrypted,
    select,
    trigger,
    trigger_field,
    ui,
    ui_visibility,
    virtual_field,
)
from pydantic import BeforeValidator, Field, field_validator

from .contract import (
    DEFAULT_EXE_NAME,
    PartialFailurePolicy,
    UpdateChannel,
    UpdateMode,
    UpdateSource,
    validate_iso_date_or_empty,
    validate_proxy_url_or_empty,
)
from .session import (
    SessionError,
    check_installation_hints,
    discover_installation,
    expand_discovery_roots_from_paths,
    list_instances,
    validate_installation,
)

DIRECT_MODE: Literal["native"] = "native"
GAME_DISCOVERY_AUTO = "-"
_GAME_PATH_FIELDS = ("working_directory", "path", "launch_path", "launcher_path")

_DIRECT_MODE_ALIASES = frozenset(
    {
        DIRECT_MODE,
        "直控",
    }
)


def normalize_direct_mode(value: object) -> Literal["native"]:
    """将兼容旧值（含 ``"直控"`` 与 ``StrEnum`` 原生值 ``"native"``）归一为 ``"native"``，拒绝不支持的来源。

    Args:
        value: 配置读入或提交的来源值。

    Returns:
        归一后的 ``"native"``。

    Raises:
        ValueError: 收到非原生直控的配置来源（如 ``shared`` / ``independent``）。
    """
    if isinstance(value, str):
        stripped = value.strip()
        if stripped in _DIRECT_MODE_ALIASES:
            return DIRECT_MODE
    raise ValueError(
        f"MaaNikki 仅支持原生直控模式（{DIRECT_MODE}），不支持: {value!r}"
    )


def _validate_exe_filename(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("可执行文件名不能为空")
    if "/" in cleaned or "\\" in cleaned or ".." in cleaned:
        raise ValueError(f"可执行文件名不能包含路径分隔符或相对跳转: {value!r}")
    return cleaned


def collect_game_entry_paths(entry: object) -> tuple[Path, ...]:
    """从 MAS 游戏管理条目中安全提取已配置的目录或可执行文件路径。"""
    info = getattr(entry, "info", None)
    if info is None:
        return ()
    paths: list[Path] = []
    for field_name in _GAME_PATH_FIELDS:
        raw = getattr(info, field_name, None)
        if isinstance(raw, Path):
            paths.append(raw)
        elif isinstance(raw, str) and raw.strip():
            paths.append(Path(raw.strip()))
    return tuple(paths)


def resolve_game_discovery_roots(
    *,
    game_entry_id: str,
    game_registry: object | None = None,
) -> tuple[str | None, tuple[Path, ...]]:
    """根据探测来源解析候选根目录集合（未指定时聚合全部游戏管理条目作为辅助候选）。"""
    registry = (
        game_registry
        if game_registry is not None
        else getattr(Config, "GameConfig", None)
    )
    cleaned = game_entry_id.strip()
    if not cleaned or cleaned == GAME_DISCOVERY_AUTO:
        if registry is None:
            return None, ()
        values_fn = getattr(registry, "values", None)
        if not callable(values_fn):
            return None, ()
        all_paths: list[Path] = []
        for entry in values_fn():
            all_paths.extend(collect_game_entry_paths(entry))
        return None, expand_discovery_roots_from_paths(all_paths)

    try:
        target_uid = UUID(cleaned)
    except ValueError as exc:
        raise SessionError(f"所选 MAS 游戏管理条目 ID 非法：{game_entry_id!r}") from exc

    getter = getattr(registry, "get", None) if registry is not None else None
    entry = getter(target_uid) if callable(getter) else None
    if entry is None:
        raise SessionError("所选 MAS 游戏管理条目不存在或已删除，请重新选择")
    info = getattr(entry, "info", None)
    display_name = str(getattr(info, "name", "") or target_uid)
    return display_name, expand_discovery_roots_from_paths(
        collect_game_entry_paths(entry)
    )


class MaaNikkiUserConfig(UserEntry):
    """MaaNikki 账号配置：纯原生直控、动态实例下拉、隐藏游戏绑定与覆写开关。"""

    @ui_visibility("game.game_id")
    def _hide_game_binding(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("game.device_id")
    def _inherited_device_visibility(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("info.if_quick_config")
    def _hide_quick_config(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("info.config_path")
    def _hide_config_path(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("info.proxy_status")
    def _hide_proxy_status(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("info.last_result")
    def _hide_last_result(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("info.plan_id")
    def _hide_plan_id(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("info.last_proxy_date")
    def _hide_last_proxy_date(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("info.proxy_times")
    def _hide_proxy_times(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("info.script_before_task")
    def _script_before_visibility(self) -> UiVisibility:
        return (
            UiVisibility.SHOW
            if self.info.if_script_before_task
            else UiVisibility.DISABLE
        )

    @ui_visibility("info.script_after_task")
    def _script_after_visibility(self) -> UiVisibility:
        return (
            UiVisibility.SHOW
            if self.info.if_script_after_task
            else UiVisibility.DISABLE
        )

    @ui_visibility("notify.only_on_failure")
    def _only_on_failure_visibility(self) -> UiVisibility:
        return UiVisibility.SHOW if self.notify.enabled else UiVisibility.DISABLE

    @ui_visibility("notify.notify_on_giant_meteor")
    def _giant_meteor_notify_visibility(self) -> UiVisibility:
        return UiVisibility.SHOW if self.notify.enabled else UiVisibility.DISABLE

    class Info(UserEntry.Info):
        mode: Annotated[
            Literal["native"],
            BeforeValidator(normalize_direct_mode),
            select(),
        ] = Field(
            default=DIRECT_MODE,
            description="配置来源（MaaNikki 仅支持原生直控）",
        )
        if_quick_config: bool = Field(
            default=False,
            description="覆写常规配置（MaaNikki 不适用）",
        )
        remained_day: Annotated[int, ui(span=8)] = Field(
            default=-1,
            ge=-1,
            description="剩余代理天数（-1 表示无限）",
        )
        last_proxy_date: str = Field(
            default="",
            description="上次代理日期（YYYY-MM-DD，东四区游戏日）",
        )
        proxy_times: int = Field(
            default=0,
            ge=0,
            le=9999,
            description="当日已代理次数",
        )
        instance_name: Annotated[
            str,
            select(option_source="instances", depends_on={"configUid": "$uid"}),
            ui(span=12),
        ] = Field(
            default="",
            description="MaaNikki 实例名称（通过 --list-instances 实时枚举）",
        )
        if_script_before_task: Annotated[bool, ui(span=6)] = Field(
            default=False,
            description="是否在任务前执行自定义脚本",
        )
        script_before_task: Annotated[FilePath, ui(span=18)] = Field(
            default=None,
            description="任务前自定义脚本路径",
        )
        if_script_after_task: Annotated[bool, ui(span=6)] = Field(
            default=False,
            description="是否在任务后执行自定义脚本",
        )
        script_after_task: Annotated[FilePath, ui(span=18)] = Field(
            default=None,
            description="任务后自定义脚本路径",
        )
        notes: Annotated[str, ui(widget="textarea", span=24)] = Field(
            default="",
            description="备注",
        )

        @field_validator("last_proxy_date")
        @classmethod
        def _check_last_proxy_date(cls, value: str) -> str:
            return validate_iso_date_or_empty(value)

    class Notify(UserEntry.Notify):
        only_on_failure: Annotated[bool, ui(span=12)] = Field(
            default=False,
            description="仅在运行异常或部分失败时推送账号通知",
        )
        notify_on_giant_meteor: Annotated[bool, ui(span=12)] = Field(
            default=True,
            description="命中巨型陨星时强制推送账号高亮提醒",
        )

    class Action(ConfigGroup):
        reset_daily_proxy: Trigger = trigger(
            timeout=15,
            description="清空当日已代理次数，允许今天再次执行自动代理",
        )

    info: Info = Field(default_factory=Info, description="用户信息")
    notify: Notify = Field(default_factory=Notify, description="用户通知")
    action: Action = Field(default_factory=Action, description="快捷操作")

    @trigger_field("action.reset_daily_proxy")
    async def _reset_daily_proxy(self) -> None:
        """清空账号当日代理次数，方便当天临时手动补跑。"""
        self.info.last_proxy_date = ""
        self.info.proxy_times = 0
        await self.commit()

    @virtual_field("info.tags")
    def compute_tags(self) -> list[TagItem]:
        """生成托管列表展示标签：实例、剩余天数、代理状态与备注。"""
        tags: list[TagItem] = []
        instance = self.info.instance_name.strip()
        if instance:
            tags.append(TagItem(text=f"实例：{instance}", color="blue"))
        else:
            tags.append(TagItem(text="实例：未选择", color="orange"))

        days = self.info.remained_day
        if days < 0:
            tags.append(TagItem(text="期限：无限", color="default"))
        elif days == 0:
            tags.append(TagItem(text="期限：已过期", color="red"))
        else:
            tags.append(TagItem(text=f"剩余 {days} 天", color="green"))

        proxy = (self.info.proxy_status or "").strip()
        if proxy:
            tags.append(TagItem(text=f"代理：{proxy}", color="blue"))
        else:
            tags.append(TagItem(text="代理：未记录", color="orange"))

        if self.info.last_proxy_date and self.info.proxy_times > 0:
            tags.append(
                TagItem(
                    text=f"已跑：{self.info.last_proxy_date}（{self.info.proxy_times} 次）",
                    color="default",
                )
            )

        notes = self.info.notes.strip()
        if notes:
            tags.append(TagItem(text=notes, color="default"))
        return tags


class MaaNikkiConfig(ScriptEntry):
    """MaaNikki 托管配置：纯声明式分组编排与隐藏游戏绑定。"""

    ui_blocks: ClassVar[tuple[DeclarativeBlock, ...]] = (
        DeclarativeBlock(("info", "action")),
        DeclarativeBlock(("updates", "execution_session")),
    )
    ui_sections: ClassVar[dict[str, UiSection]] = {
        "group:updates": UiSection(collapsible=True, default_collapsed=False),
        "group:execution_session": UiSection(collapsible=True, default_collapsed=True),
    }

    @ui_visibility("game.game_id")
    def _hide_game_binding(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("game.device_id")
    def _inherited_device_visibility(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("info.failure_replay_enabled")
    def _failure_replay_visibility(self) -> UiVisibility:
        return (
            UiVisibility.SHOW
            if Plugin.services.get("obs.save_replay") is not None
            else UiVisibility.HIDE
        )

    @ui_visibility("action.last_action_result")
    def _disable_last_action_result(self) -> UiVisibility:
        return UiVisibility.DISABLE

    class Info(ScriptEntry.Info):
        name: Annotated[str, ui(span=16)] = Field(
            default="MaaNikki", description="托管名称"
        )
        exe_name: Annotated[str, ui(span=8)] = Field(
            default=DEFAULT_EXE_NAME,
            description="主程序文件名（一般保持默认 MaaNikki.exe）",
        )
        install_dir: Annotated[FolderPath, ui(span=24)] = Field(
            default=None,
            description="MaaNikki 安装目录（包含 MaaNikki.exe 与 interface.json）",
        )
        if_elevated: Annotated[bool, ui(span=8)] = Field(
            default=False,
            description="以管理员权限启动 MaaNikki",
        )
        if_kill_on_cancel: Annotated[bool, ui(span=8)] = Field(
            default=True,
            description="任务取消或超时时自动结束残留进程",
        )
        attach_failure_screenshots: Annotated[bool, ui(span=8)] = Field(
            default=True,
            description="出错或部分失败时在通知中附带最新截图",
        )
        failure_replay_enabled: Annotated[bool, ui(span=8)] = Field(
            default=False,
            description="出错或部分失败时自动保存 OBS 失败回放",
        )
        proxy_times_limit: Annotated[int, ui(span=8)] = Field(
            default=0,
            ge=0,
            le=9999,
            description="每日运行次数上限（0 表示不限制）",
        )
        run_times_limit: Annotated[int, ui(span=8)] = Field(
            default=2,
            ge=1,
            le=10,
            description="单轮失败后的最大重试次数",
        )
        partial_failure_policy: Annotated[
            PartialFailurePolicy,
            select(),
            ui(span=8),
        ] = Field(
            default=PartialFailurePolicy.WARN_AND_PASS,
            description="仅部分任务失败时的处理方式",
        )
        run_timeout_minutes: Annotated[int, ui(span=12)] = Field(
            default=60,
            ge=5,
            le=360,
            description="单次运行总超时时长（分钟）",
        )
        stall_timeout_minutes: Annotated[int, ui(span=12)] = Field(
            default=15,
            ge=2,
            le=120,
            description="长时间无进展时的超时时长（分钟）",
        )
        poll_interval_seconds: Annotated[float, ui(span=8)] = Field(
            default=2.0,
            ge=0.5,
            le=30.0,
            description="运行状态与日志刷新间隔（秒）",
        )
        graceful_stop_timeout_seconds: Annotated[float, ui(span=8)] = Field(
            default=20.0,
            ge=3.0,
            le=120.0,
            description="请求正常退出后的最长等待时长（秒）",
        )
        startup_control_timeout_seconds: Annotated[float, ui(span=8)] = Field(
            default=30.0,
            ge=5.0,
            le=180.0,
            description="启动后等待程序就绪的最长时长（秒）",
        )
        notes: Annotated[str, ui(widget="textarea", span=24)] = Field(
            default="",
            description="备注",
        )

        @field_validator("exe_name")
        @classmethod
        def _check_exe_name(cls, value: str) -> str:
            return _validate_exe_filename(value)

    class Action(ConfigGroup):
        discover_game_id: Annotated[
            str,
            select(option_source="games"),
            ui(span=24),
        ] = Field(
            default=GAME_DISCOVERY_AUTO,
            description="默认自动扫描常见目录与游戏管理，也可指定一个 MAS 游戏管理条目作为查找来源",
        )
        discover_install: Trigger = trigger(
            timeout=30,
            description="按所选查找来源自动定位 MaaNikki 安装目录并填入",
        )
        test_contract: Trigger = trigger(
            timeout=30,
            description="检查安装目录是否有效并读取可用的 MaaNikki 实例列表",
        )
        last_action_result: Annotated[str, ui(span=24)] = Field(
            default="",
            description="最近一次查找或环境检查的结果",
        )

    class Updates(ConfigGroup):
        mode: Annotated[
            UpdateMode,
            select(),
            ui(span=8),
        ] = Field(
            default=UpdateMode.OFF,
            description="任务开始前是否自动检查或更新 MaaNikki",
        )
        source: Annotated[
            UpdateSource,
            select(),
            ui(span=8, show_when={"updates.mode": ["check_only", "auto_apply"]}),
        ] = Field(
            default=UpdateSource.AUTO,
            description="更新下载来源（自动优先 Mirror 酱 / GitHub / Mirror 酱）",
        )
        channel: Annotated[
            UpdateChannel,
            select(),
            ui(span=8, show_when={"updates.mode": ["check_only", "auto_apply"]}),
        ] = Field(
            default=UpdateChannel.STABLE,
            description="更新版本频道（正式版 / 尝鲜版）",
        )
        mirror_cdk: Annotated[
            str,
            encrypted(),
            ui(
                span=12,
                show_when={
                    "updates.mode": ["check_only", "auto_apply"],
                    "updates.source": ["auto", "mirrorchyan"],
                },
            ),
        ] = Field(
            default="",
            description="Mirror 酱 CDK（加密保存，仅通过环境变量安全传递给 MaaNikki）",
        )
        github_pat: Annotated[
            str,
            encrypted(),
            ui(
                span=12,
                show_when={
                    "updates.mode": ["check_only", "auto_apply"],
                    "updates.source": ["auto", "github"],
                },
            ),
        ] = Field(
            default="",
            description="GitHub 访问令牌（可选，用于避免限流，加密保存）",
        )
        proxy_url: Annotated[
            str,
            ui(span=24, show_when={"updates.mode": ["check_only", "auto_apply"]}),
        ] = Field(
            default="",
            description="更新代理地址（可选，支持 http://、https://、socks5://）",
        )

        @field_validator("proxy_url")
        @classmethod
        def _check_proxy_url(cls, value: str) -> str:
            return validate_proxy_url_or_empty(value)

    info: Info = Field(default_factory=Info, description="基础与运行设置")
    action: Action = Field(default_factory=Action, description="快速定位与环境检查")
    updates: Updates = Field(default_factory=Updates, description="自动更新设置")
    users: ConfigCollection[MaaNikkiUserConfig] = collection(MaaNikkiUserConfig)

    @trigger_field("action.discover_install")
    async def _discover_install(self) -> None:
        """探测本机常见目录或所选 MAS 游戏管理条目中的 MaaNikki 安装并写回路径。"""
        try:
            selected_name, game_roots = resolve_game_discovery_roots(
                game_entry_id=self.action.discover_game_id,
            )
        except SessionError as exc:
            message = f"查找失败：{exc}"
            self.action.last_action_result = message
            await self.commit()
            raise PluginError(message) from exc

        if selected_name is not None:
            found = discover_installation(
                exe_name=self.info.exe_name,
                search_roots=game_roots,
            )
            if found is None:
                message = (
                    f"未在所选游戏管理条目「{selected_name}」的目录或同级 MaaNikki "
                    f"目录中找到 {self.info.exe_name}，请手动选择安装目录"
                )
                self.action.last_action_result = message
                await self.commit()
                raise PluginError(message)
            self.info.install_dir = found
            self.action.last_action_result = (
                f"已从游戏管理「{selected_name}」定位到 MaaNikki 目录：{found}"
            )
            await self.commit()
            return

        found = discover_installation(
            exe_name=self.info.exe_name,
            extra_roots=game_roots,
        )
        if found is None:
            message = f"未在常见目录或 MAS 游戏管理路径中找到 {self.info.exe_name}，请手动选择安装目录"
            self.action.last_action_result = message
            await self.commit()
            raise PluginError(message)
        self.info.install_dir = found
        self.action.last_action_result = f"已定位到 MaaNikki 安装目录：{found}"
        await self.commit()

    @trigger_field("action.test_contract")
    async def _test_contract(self) -> None:
        """校验安装目录并读取 MaaNikki 可用实例列表。"""
        try:
            exe_path = validate_installation(
                install_dir=self.info.install_dir,
                exe_name=self.info.exe_name,
            )
            hints = check_installation_hints(install_dir=exe_path.parent)
            instances = await list_instances(exe_path=exe_path)
        except SessionError as exc:
            message = f"环境检查失败：{exc}"
            self.action.last_action_result = message
            await self.commit()
            raise PluginError(message) from exc
        names = "、".join(instances) if instances else "（暂无实例）"
        hint_suffix = f"；提示：{'；'.join(hints)}" if hints else ""
        self.action.last_action_result = (
            f"环境检查通过：已检测到 {len(instances)} 个实例（{names}）{hint_suffix}"
        )
        await self.commit()
