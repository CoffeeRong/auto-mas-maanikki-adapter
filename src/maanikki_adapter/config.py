"""L2：MaaNikki 纯声明式配置模型（兼容 AUTO-MAS >=5.10.0b2,<5.11）。"""

from __future__ import annotations

from typing import Annotated, Literal

from auto_mas_core import (
    ConfigCollection,
    FilePath,
    FolderPath,
    ScriptEntry,
    TagItem,
    UiVisibility,
    UserEntry,
    collection,
    select,
    ui,
    ui_visibility,
    virtual_field,
)
from pydantic import BeforeValidator, Field, field_validator

from .contract import (
    DEFAULT_EXE_NAME,
    PartialFailurePolicy,
    validate_iso_date_or_empty,
)

DIRECT_MODE: Literal["native"] = "native"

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

    info: Info = Field(default_factory=Info, description="用户信息")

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
    """MaaNikki 托管配置：纯声明式运行参数与隐藏游戏绑定。"""

    @ui_visibility("game.game_id")
    def _hide_game_binding(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("game.device_id")
    def _inherited_device_visibility(self) -> UiVisibility:
        return UiVisibility.HIDE

    @ui_visibility("execution_session.target")
    def _hide_execution_session(self) -> UiVisibility:
        return UiVisibility.HIDE

    class Info(ScriptEntry.Info):
        name: str = Field(default="MaaNikki", description="托管名称")
        install_dir: Annotated[FolderPath, ui(span=24)] = Field(
            default=None,
            description="MaaNikki 安装根目录（含可执行文件与 interface.json）",
        )
        exe_name: Annotated[str, ui(span=12)] = Field(
            default=DEFAULT_EXE_NAME,
            description="MaaNikki 可执行文件名",
        )
        if_elevated: Annotated[bool, ui(span=8)] = Field(
            default=False,
            description="以管理员权限启动（UAC 提权）",
        )
        if_kill_on_cancel: Annotated[bool, ui(span=8)] = Field(
            default=True,
            description="取消或超时后强制结束残留进程",
        )
        attach_failure_screenshots: Annotated[bool, ui(span=8)] = Field(
            default=True,
            description="失败或部分失败时附带最新诊断截图到通知",
        )
        proxy_times_limit: Annotated[int, ui(span=8)] = Field(
            default=0,
            ge=0,
            le=9999,
            description="每日代理次数上限（0 表示不限）",
        )
        run_times_limit: Annotated[int, ui(span=8)] = Field(
            default=2,
            ge=1,
            le=10,
            description="单轮最大重试次数",
        )
        run_timeout_minutes: Annotated[int, ui(span=8)] = Field(
            default=60,
            ge=5,
            le=360,
            description="单次运行总超时（分钟）",
        )
        stall_timeout_minutes: Annotated[int, ui(span=8)] = Field(
            default=15,
            ge=2,
            le=120,
            description="状态与日志无变化停滞超时（分钟）",
        )
        partial_failure_policy: Annotated[
            PartialFailurePolicy,
            select(),
            ui(span=8),
        ] = Field(
            default=PartialFailurePolicy.WARN_AND_PASS,
            description="退出码 2（部分失败）处理策略",
        )
        poll_interval_seconds: Annotated[float, ui(span=8)] = Field(
            default=2.0,
            ge=0.5,
            le=30.0,
            description="HTTP 状态与日志轮询间隔（秒）",
        )
        graceful_stop_timeout_seconds: Annotated[float, ui(span=8)] = Field(
            default=20.0,
            ge=3.0,
            le=120.0,
            description="优雅停机等待超时（秒）",
        )
        startup_control_timeout_seconds: Annotated[float, ui(span=8)] = Field(
            default=30.0,
            ge=5.0,
            le=180.0,
            description="等待控制文件就绪超时（秒）",
        )
        notes: Annotated[str, ui(widget="textarea", span=24)] = Field(
            default="",
            description="备注",
        )

        @field_validator("exe_name")
        @classmethod
        def _check_exe_name(cls, value: str) -> str:
            return _validate_exe_filename(value)

    info: Info = Field(default_factory=Info, description="脚本信息")
    users: ConfigCollection[MaaNikkiUserConfig] = collection(MaaNikkiUserConfig)
