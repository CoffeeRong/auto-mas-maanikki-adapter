"""轻量 auto-mas-core 5.10.0b2+ 契约替身与确定性时钟/进程/HTTP 假对象。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import shutil
import sys
import types
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum, StrEnum
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field

CST = timezone(timedelta(hours=8))
FIXED_START = datetime(2026, 12, 26, 4, 0, 0, tzinfo=CST)
FIXED_END = datetime(2026, 12, 26, 4, 18, 12, tzinfo=CST)
SAMPLE_TOKEN = "a" * 64


class FakeClock:
    """确定性单调时钟（零真实时间依赖）。"""

    def __init__(self, initial: float = 100.0) -> None:
        self.value = initial
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.value

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.value += seconds


class FakeStreamProcess:
    """模拟 ``asyncio.subprocess.Process`` 的输出流与退出码。"""

    def __init__(
        self,
        *,
        stdout: bytes = b"",
        stderr: bytes = b"",
        returncode: int | None = 0,
    ) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode

    async def communicate(self) -> tuple[bytes, bytes]:
        return self._stdout, self._stderr


class FakeProcessManager:
    """模拟 ``auto_mas_core.utils.ProcessManager`` 行为。"""

    def __init__(
        self,
        *,
        running_sequence: list[bool] | None = None,
        returncode: int | None = 0,
        stdout: bytes = b"",
        stderr: bytes = b"",
        on_open: Callable[[Path, tuple[str, ...]], None] | None = None,
        stay_alive_after_stop: bool = False,
        initial_pid: int | None = 4242,
    ) -> None:
        self._running_sequence = list(running_sequence or [])
        self._running = True
        self._on_open = on_open
        self._stay_alive_after_stop = stay_alive_after_stop
        self.main_pid: int | None = initial_pid
        self.launched_process = FakeStreamProcess(
            stdout=stdout,
            stderr=stderr,
            returncode=returncode,
        )
        self.opened_calls: list[tuple[Path, tuple[str, ...], dict[str, Any]]] = []
        self.searched_targets: list[Any] = []
        self.killed = False
        self.cleared = False

    async def open_process(
        self,
        program: Path | str,
        *args: str,
        cwd: Path | None = None,
        target_process: Any = None,
        stdin: int = -1,
        stdout: int = -1,
        stderr: int = -1,
        null_stream_to_pipe: bool = False,
        elevated: bool = False,
        breakaway: bool = False,
        owned: bool = True,
        env: dict[str, str] | None = None,
    ) -> None:
        path = Path(program)
        self.opened_calls.append(
            (
                path,
                args,
                {
                    "cwd": cwd,
                    "target_process": target_process,
                    "null_stream_to_pipe": null_stream_to_pipe,
                    "elevated": elevated,
                    "owned": owned,
                    "env": env,
                },
            )
        )
        if self._on_open is not None:
            self._on_open(path, args)

    async def search_process(
        self,
        target_process: Any,
        timeout_seconds: float = 60.0,
        min_create_time: float | None = None,
        *,
        owned: bool = True,
    ) -> None:
        self.searched_targets.append((target_process, timeout_seconds, owned))
        pid = getattr(target_process, "pid", None)
        if pid is not None:
            self.main_pid = pid

    async def is_running(self) -> bool:
        if self._running_sequence:
            state = self._running_sequence.pop(0)
            self._running = state
            return state
        return self._running

    def mark_exited(self, *, returncode: int = 0) -> None:
        self._running = False
        self._running_sequence.clear()
        self.launched_process.returncode = returncode

    async def kill(self) -> None:
        self.killed = True
        if not self._stay_alive_after_stop:
            self._running = False
            self._running_sequence.clear()

    async def clear(self) -> None:
        self.cleared = True


def make_http_client(
    handler: Callable[[httpx.Request], httpx.Response],
) -> httpx.AsyncClient:
    """基于 ``httpx.MockTransport`` 构造零网络 HTTP 客户端。"""
    return httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        timeout=httpx.Timeout(5.0),
        trust_env=False,
    )


def make_control_json(
    *,
    pid: int = 9001,
    port: int = 12701,
    stop_token: str = SAMPLE_TOKEN,
    instance_id: str = "inst-1",
    instance_name: str = "全套日常",
) -> str:
    """构造合法的 ``ControlInfo v1`` JSON 字符串。"""
    return json.dumps(
        {
            "schema_version": 1,
            "pid": pid,
            "webserver_port": port,
            "stop_token": stop_token,
            "instance_id": instance_id,
            "instance_name": instance_name,
        },
        ensure_ascii=False,
    )


def make_report_json(
    *,
    outcome: str = "succeeded",
    exit_code: int = 0,
    instance_name: str = "全套日常",
    message: str = "任务执行完成",
    summary_lines: list[str] | None = None,
    highlights: list[str] | None = None,
    failed_tasks: list[dict[str, str]] | None = None,
    diagnostics_dir: str | None = None,
) -> str:
    """构造合法的 ``RunReport v1`` JSON 字符串。"""
    return json.dumps(
        {
            "schema_version": 1,
            "outcome": outcome,
            "exit_code": exit_code,
            "instance_name": instance_name,
            "started_at": FIXED_START.isoformat(),
            "finished_at": FIXED_END.isoformat(),
            "message": message,
            "summary_lines": summary_lines if summary_lines is not None else ["日常完成"],
            "highlights": highlights if highlights is not None else [],
            "failed_tasks": failed_tasks if failed_tasks is not None else [],
            "diagnostics_dir": diagnostics_dir,
        },
        ensure_ascii=False,
    )


def install_auto_mas_core_stub() -> None:
    """在未安装真实 ``auto-mas-core>=5.10.0b2,<5.11`` 的环境下注入兼容契约替身。"""
    if "auto_mas_core" in sys.modules or importlib.util.find_spec("auto_mas_core") is not None:
        return

    _TS_PATTERN = re.compile(r"^\d{8}-\d{6}(?:-\d+)?$")
    _META_FILES = frozenset({"_mas_base", "_mas_mode"})

    @dataclass(frozen=True)
    class DeclarativeBlock:
        groups: tuple[str, ...]

    @dataclass(frozen=True)
    class UiSection:
        step: str | None = None
        collapsible: bool = False
        default_collapsed: bool = False

    class UiVisibility(str, Enum):
        SHOW = "show"
        HIDE = "hide"
        DISABLE = "disable"
        MASKED = "masked"

    class TaskMode(StrEnum):
        AUTO_PROXY = "AutoProxy"
        SCRIPT_CONFIG = "ScriptConfig"
        SCRIPT_VIEW = "ScriptView"

    class TagItem(BaseModel):
        text: str
        color: str

    class ConfigGroup(BaseModel):
        pass

    class ConfigCollection(dict):
        @classmethod
        def __class_getitem__(cls, _item: Any) -> type[ConfigCollection]:
            return cls

        def __init__(self, entry_types: list[type] | None = None) -> None:
            super().__init__()
            self.entry_types: dict[str, type] = {
                cls.__name__: cls for cls in (entry_types or [])
            }
            self.owner: Any = None

        def add(self, entry_type: type, *, payload: dict[str, Any]) -> UUID:
            uid = uuid4()
            entry = entry_type(**payload)
            if self.owner is not None:
                entry._stub_parent = self.owner
            self[uid] = entry
            return uid

        async def commit(self) -> None:
            return None

    def collection(*entry_types: type) -> Any:
        return Field(default_factory=lambda: ConfigCollection(list(entry_types)))

    @dataclass(frozen=True)
    class SelectMarker:
        endpoint: str | None = None
        ordered: bool = False
        plan_type: str | None = None
        option_source: str | None = None
        depends_on: tuple[tuple[str, str], ...] = ()

    @dataclass(frozen=True)
    class UiMarker:
        widget: str | None = None
        span: int | None = None
        show_when: Mapping[str, Any] | None = None

    @dataclass(frozen=True)
    class EncryptedMarker:
        pass

    def encrypted() -> EncryptedMarker:
        return EncryptedMarker()

    def select(
        *,
        endpoint: str | None = None,
        ordered: bool = False,
        plan_type: str | None = None,
        option_source: str | None = None,
        depends_on: Mapping[str, str] | None = None,
    ) -> SelectMarker:
        return SelectMarker(
            endpoint=endpoint,
            ordered=ordered,
            plan_type=plan_type,
            option_source=option_source,
            depends_on=tuple(depends_on.items()) if depends_on else (),
        )

    def ui(
        *,
        widget: str | None = None,
        span: int | None = None,
        show_when: Mapping[str, Any] | None = None,
    ) -> UiMarker:
        return UiMarker(widget=widget, span=span, show_when=show_when)

    def ui_visibility(path: str) -> Callable[[Callable[..., UiVisibility]], Callable[..., UiVisibility]]:
        def decorator(func: Callable[..., UiVisibility]) -> Callable[..., UiVisibility]:
            setattr(func, "__ui_visibility_path__", path)
            return func

        return decorator

    class PluginError(RuntimeError):
        def __init__(self, message: str, *, payload: dict[str, Any] | None = None) -> None:
            super().__init__(message)
            self.payload = payload

    Trigger = UUID | None

    def trigger(*, timeout: float, description: str | None = None) -> Any:
        return Field(default=None, description=description)

    def trigger_field(
        path: str, *, finish_on_cancel: bool = False
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            setattr(func, "__trigger_field_path__", path)
            setattr(func, "__trigger_finish_on_cancel__", finish_on_cancel)
            return func

        return decorator

    def virtual_field(path: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
            setattr(func, "__virtual_field_path__", path)
            return func

        return decorator

    def plugin_route(
        path: str,
        *,
        methods: list[str] | tuple[str, ...] | None = None,
        local_tool: bool = False,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        method_tuple = ("GET",) if methods is None else tuple(m.upper() for m in methods)

        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            setattr(
                fn,
                "__plugin_routes__",
                [{"path": path, "methods": method_tuple, "local_tool": local_tool}],
            )
            return fn

        return decorator

    class GameBinding(BaseModel):
        game_id: str = "-"
        device_id: str = "-"

    class ConfigEntry(BaseModel):
        model_config = ConfigDict(arbitrary_types_allowed=True)
        uid: UUID = Field(default_factory=uuid4)

        def model_post_init(self, __context: Any) -> None:
            self._stub_parent: Any = None
            for field_name in type(self).model_fields:
                val = getattr(self, field_name, None)
                if isinstance(val, ConfigCollection):
                    val.owner = self

        @property
        def root(self) -> Any:
            cur: Any = self
            while getattr(cur, "_stub_parent", None) is not None:
                cur = cur._stub_parent
            return cur

        async def activate(self) -> None:
            return None

        async def commit(self) -> None:
            return None

    class UserEntry(ConfigEntry):
        game: GameBinding = Field(default_factory=GameBinding)

        class Info(ConfigGroup):
            supported_modes: list[str] | None = None
            name: str = "新用户"
            enabled: bool = True
            config_path: str = ""
            mode: Literal["脚本", "用户", "直控"] = "脚本"
            if_quick_config: bool = True
            proxy_status: str = ""
            last_result: str = ""
            plan_id: UUID | str = "-"
            tags: list[TagItem] | None = None

        class Notify(ConfigGroup):
            enabled: bool = False

        info: Info = Field(default_factory=Info)
        notify: Notify = Field(default_factory=Notify)

    class ScriptEntry(ConfigEntry):
        game: GameBinding = Field(default_factory=GameBinding)

        class Info(ConfigGroup):
            supported_modes: list[str] | None = None
            name: str = "新脚本"

        info: Info = Field(default_factory=Info)
        users: ConfigCollection = collection(UserEntry)

    class LogRecord(ConfigEntry):
        class Info(ConfigGroup):
            content: list[str] = Field(default_factory=list)
            status: str = "未开始监看日志"
            phase: str = ""
            start_time: datetime = FIXED_START

        info: Info = Field(default_factory=Info)

        async def append_content(self, *lines: str) -> None:
            self.info.content.extend(lines)

        async def set_state(self, **fields: object) -> None:
            for key, value in fields.items():
                setattr(self.info, key, value)

    class TaskUserItem(ConfigEntry):
        class Info(ConfigGroup):
            user_id: str = ""
            name: str = ""
            status: str = "等待"
            params: dict[str, Any] = Field(default_factory=dict)

        info: Info = Field(default_factory=Info)
        logs: ConfigCollection = collection(LogRecord)

        def model_post_init(self, __context: Any) -> None:
            super().model_post_init(__context)
            self._completion_details: tuple[str, ...] = ()
            self._published_log_analysis: list[tuple[tuple[Any, ...], str | None]] = []

        def set_completion_details(self, lines: tuple[str, ...]) -> None:
            self._completion_details = tuple(lines)

        async def publish_log_analysis(
            self,
            *,
            nodes: tuple[Any, ...],
            close_reason: str | None = None,
        ) -> None:
            self._published_log_analysis.append((tuple(nodes), close_reason))

        @property
        def status(self) -> str:
            return self.info.status

        async def set_state(self, **fields: object) -> None:
            for key, value in fields.items():
                setattr(self.info, key, value)

    class TaskScriptItem(ConfigEntry):
        class Info(ConfigGroup):
            script_id: str = ""
            script_type: str = ""
            name: str = ""
            status: str = "等待"
            params: dict[str, Any] = Field(default_factory=dict)

        class Current(ConfigGroup):
            index: UUID | None = None
            log: str = ""

        info: Info = Field(default_factory=Info)
        current: Current = Field(default_factory=Current)
        users: ConfigCollection = collection(TaskUserItem)

        @property
        def task_info(self) -> Any:
            return self.root if isinstance(self.root, TaskItem) else None

    class TaskItem(ConfigEntry):
        class Info(ConfigGroup):
            name: str = ""
            mode: TaskMode = TaskMode.AUTO_PROXY
            status: Literal["pending", "running", "success", "error", "cancelled"] = "pending"

        info: Info = Field(default_factory=Info)
        scripts: ConfigCollection = collection(TaskScriptItem)
        _native_config_action: str | None = None

        @property
        def native_config_action(self) -> str | None:
            return self._native_config_action

    _ns = {
        "TaskMode": TaskMode,
        "TagItem": TagItem,
        "GameBinding": GameBinding,
        "ConfigCollection": ConfigCollection,
    }
    for _cls in (
        UserEntry.Info,
        UserEntry.Notify,
        UserEntry,
        ScriptEntry.Info,
        ScriptEntry,
        LogRecord.Info,
        LogRecord,
        TaskUserItem.Info,
        TaskUserItem,
        TaskScriptItem.Info,
        TaskScriptItem,
        TaskItem.Info,
        TaskItem,
    ):
        _cls.model_rebuild(_types_namespace=_ns)

    class DeviceHandle:
        pass

    @dataclass(frozen=True)
    class ScriptSkip:
        reason: str

    @dataclass
    class RestoreContext:
        config: Any
        script_config: Any
        script_id: str
        user_id: str | None = None
        force: bool = False

    @dataclass
    class ConfigRestorePool:
        key: str
        kind: Literal["user", "script"]
        files: Callable[[RestoreContext], Awaitable[Mapping[str, Path | str | bytes] | None]] | None = None
        backup_root: Callable[[RestoreContext], Awaitable[Path | None]] | None = None
        preview: Callable[[RestoreContext, str], Awaitable[dict[str, Any]]] | None = None
        restore: Callable[[RestoreContext, str], Awaitable[None]] | None = None
        editor_scope: Literal["user", "script"] | None = None
        editor_events: tuple[Literal["enter", "save", "leave"], ...] = ("enter", "save")

    ExecutionSessionCheckReason = Literal[
        "unsupported_config",
        "unsupported_platform",
        "unsupported_session",
        "missing_dependency",
    ]

    @dataclass(frozen=True)
    class _StubSessionRef:
        kind: str = "main"

    @dataclass(frozen=True)
    class ExecutionSessionCheckContext:
        session: Any = _StubSessionRef()

    @dataclass(frozen=True)
    class ScriptTypeDecl:
        script_type: type[ScriptEntry]
        user_type: type[UserEntry]
        expander_class: type[Any]
        plan_type: type[Any] | None = None
        supported_modes: tuple[TaskMode, ...] = (
            TaskMode.AUTO_PROXY,
            TaskMode.SCRIPT_VIEW,
            TaskMode.SCRIPT_CONFIG,
        )
        activity_game: str | None = None
        supports_mod_avd: bool = False
        restore_pools: tuple[ConfigRestorePool, ...] = ()
        execution_session_check: Callable[..., Any] | None = None

    class ScriptAdapterPlugin:
        script_type_key: ClassVar[str] = ""
        decl: ClassVar[ScriptTypeDecl | None] = None

        def __init__(self, config: Any = None, record: Any = None) -> None:
            if (
                self.decl is None
                or self.decl.script_type is ScriptEntry
                or self.decl.user_type is UserEntry
                or not self.decl.supported_modes
            ):
                raise ValueError("decl 声明不完整")
            users_field = self.decl.script_type.model_fields["users"]
            factory = users_field.default_factory
            declared = factory().entry_types if factory is not None else {}
            if list(declared.values()) != [self.decl.user_type]:
                raise ValueError("script_type.users 须以 collection(user_type) 收窄")

    class UserExpander:
        @classmethod
        def __class_getitem__(cls, _item: Any) -> type[UserExpander]:
            return cls

        def __init__(
            self,
            script: TaskScriptItem,
            config: ScriptEntry,
            *,
            device: DeviceHandle | None = None,
        ) -> None:
            self.script_info = script
            self.task_info = script.task_info
            self.script_config = config
            self.device = device
            self.cancelled = False
            self.error: BaseException | None = None

        def can_run_user(self, entry: UserEntry) -> bool:
            return self.task_info.mode != TaskMode.AUTO_PROXY or entry.info.enabled

    class ModeWorker:
        mode: ClassVar[TaskMode]

        def __init__(
            self,
            expander: UserExpander,
            user: TaskUserItem,
            config: UserEntry | None,
            *,
            device: DeviceHandle | None = None,
        ) -> None:
            self.expander = expander
            self.task_info = expander.task_info
            self.script_info = expander.script_info
            self.user_info = user
            self.user_config = config
            self.device = device
            self.cancelled = False
            self.error: BaseException | None = None

    class AutoProxyWorker(ModeWorker):
        mode = TaskMode.AUTO_PROXY

    class ScriptConfigWorker(ModeWorker):
        mode = TaskMode.SCRIPT_CONFIG

    class ScriptViewWorker(ModeWorker):
        mode = TaskMode.SCRIPT_VIEW

    @dataclass
    class ProcessInfo:
        pid: int | None = None
        name: str | None = None
        exe: str | None = None
        cmdline: list[str] | None = None

    @dataclass
    class ProcessResult:
        stdout: str
        stderr: str
        returncode: int

    class _StubProcessRunner:
        @staticmethod
        async def run_process(
            program: Path | str,
            *args: str,
            cwd: Path | None = None,
            timeout: float = 60.0,
            kill_tree_on_cancel: bool = False,
        ) -> ProcessResult:
            return ProcessResult(stdout="", stderr="", returncode=0)

    class ComboBoxItem(BaseModel):
        label: str
        value: str

    class ComboBoxOut(BaseModel):
        code: int = 200
        status: str = "success"
        message: str = ""
        data: list[ComboBoxItem] = Field(default_factory=list)

    HistoryStatus = Literal["success", "error", "skipped", "cancelled"]
    HistoryAttachmentKind = Literal["log", "image", "video", "diagnostic"]

    class HistoryAttachmentInput(BaseModel):
        path: Path
        kind: HistoryAttachmentKind
        role: str
        display_name: str
        archive_mode: Literal["move", "copy"] = "move"

    class HistoryWrite(BaseModel):
        time: datetime
        username: str
        script_name: str
        status: HistoryStatus
        message: str
        logs: str
        data: dict[str, Any] = Field(default_factory=dict)
        attachments: list[HistoryAttachmentInput] = Field(default_factory=list)

    NodeDisplayStatus = Literal[
        "success", "skipped", "failed", "exception", "running", "warning", "info"
    ]

    class Node(BaseModel, frozen=True):
        sequence: int
        node_type: str
        text: str
        source: Literal["file", "push", "mas", "custom"]
        timestamp: float | None = None
        node_id: str | None = None
        revision: int = 1
        withdrawn: bool = False
        status: NodeDisplayStatus = "info"
        attributes: tuple[Any, ...] = ()

    def image_reference(image_id: str) -> str:
        return f"notify-image://{image_id}"

    @dataclass(frozen=True)
    class NotificationImage:
        id: str
        data: bytes | None = None
        url: str | None = None
        alt: str = ""
        mime_type: str = "image/png"

        def __post_init__(self) -> None:
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", self.id) is None:
                raise ValueError("通知图片资源 ID 格式无效")
            if self.data is None and not self.url:
                raise ValueError("通知图片资源必须提供 data 或 url")

    @dataclass(frozen=True)
    class NotifyPayload:
        title: str
        text: str
        html: str | None = None
        images: tuple[NotificationImage, ...] = ()

    @dataclass(frozen=True)
    class TaskResultReport:
        start_time: str
        end_time: str
        completed_count: int
        uncompleted_count: int
        result: str
        summary_title: str | None = None
        screenshots: tuple[dict[str, str], ...] = ()

        @classmethod
        def from_message(cls, message: Mapping[str, Any]) -> TaskResultReport:
            raw_shots = message.get("screenshots") or ()
            return cls(
                start_time=str(message["start_time"]),
                end_time=str(message["end_time"]),
                completed_count=int(message["completed_count"]),
                uncompleted_count=int(message["uncompleted_count"]),
                result=str(message["result"]),
                summary_title=(
                    str(message["summary_title"])
                    if message.get("summary_title") is not None
                    else None
                ),
                screenshots=tuple(dict(item) for item in raw_shots),
            )

        def template_context(self) -> dict[str, object]:
            ctx: dict[str, object] = {
                "start_time": self.start_time,
                "end_time": self.end_time,
                "completed_count": self.completed_count,
                "uncompleted_count": self.uncompleted_count,
                "result": self.result,
            }
            if self.screenshots:
                ctx["screenshots"] = list(self.screenshots)
            return ctx

    class _StubLogger:
        def __init__(self, name: str) -> None:
            self.name = name
            self.records: list[tuple[str, str]] = []

        def info(self, msg: str) -> None:
            self.records.append(("info", msg))

        def warning(self, msg: str) -> None:
            self.records.append(("warning", msg))

        def error(self, msg: str) -> None:
            self.records.append(("error", msg))

    class _StubHistory:
        def __init__(self) -> None:
            self.records: list[HistoryWrite] = []

        async def record(self, record: HistoryWrite) -> HistoryWrite:
            self.records.append(record)
            return record

    class _StubNotify:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []
            self.user_calls: list[dict[str, Any]] = []

        def user_target(self, user_config: object) -> dict[str, object]:
            return {"scope": "user", "config": user_config}

        async def dispatch_task_notification(
            self,
            payload: NotifyPayload,
            targets: list[object],
            *,
            task_info: object | None = None,
        ) -> None:
            self.user_calls.append(
                {"payload": payload, "targets": targets, "task_info": task_info}
            )

        async def push_proxy_result(
            self,
            *,
            title: str,
            report: TaskResultReport,
            task_info: object | None = None,
            images: Sequence[NotificationImage] = (),
        ) -> None:
            self.calls.append(
                {
                    "title": title,
                    "report": report,
                    "task_info": task_info,
                    "images": tuple(images),
                }
            )

    class _StubServices:
        def __init__(self) -> None:
            self._items: dict[str, Any] = {}

        def get(self, name: str, default: Any = None) -> Any:
            return self._items.get(name, default)

    class _StubPlugin:
        services = _StubServices()

    class _StubConfig:
        data_path = Path("data")
        ScriptConfig: dict[UUID, Any] = {}
        GameConfig: dict[UUID, Any] = {}

    class _StubArchive:
        META_FILE_NAMES = _META_FILES

        @staticmethod
        def get_backup_dir(store_root: Path, ts: str) -> Path | None:
            if not _TS_PATTERN.match(str(ts)):
                return None
            dest = store_root / str(ts)
            return dest if dest.is_dir() else None

        @staticmethod
        def dir_files(source: Path) -> dict[str, Path]:
            return {
                p.relative_to(source).as_posix(): p
                for p in sorted(source.rglob("*"))
                if p.is_file()
            }

        @staticmethod
        def archive_files(
            files: Mapping[str, Path | str | bytes],
            store_root: Path,
            *,
            keep: int = 10,
            force: bool = False,
        ) -> Path | None:
            store_root.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256()
            for rel in sorted(files):
                src = files[rel]
                data = (
                    src
                    if isinstance(src, bytes)
                    else src.encode("utf-8")
                    if isinstance(src, str)
                    else Path(src).read_bytes()
                )
                digest.update(rel.encode("utf-8"))
                digest.update(data)
            stamp = "20261226-040000"
            dest = store_root / stamp
            serial = 1
            while dest.exists():
                serial += 1
                dest = store_root / f"{stamp}-{serial}"
            dest.mkdir(parents=True, exist_ok=True)
            for rel, src in files.items():
                out = dest / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(src, Path):
                    shutil.copyfile(src, out)
                else:
                    out.write_bytes(src.encode("utf-8") if isinstance(src, str) else src)
            return dest

    root = types.ModuleType("auto_mas_core")
    root.__dict__.update(
        {
            "AutoProxyWorker": AutoProxyWorker,
            "Config": _StubConfig,
            "ConfigCollection": ConfigCollection,
            "ConfigGroup": ConfigGroup,
            "ConfigRestorePool": ConfigRestorePool,
            "DeclarativeBlock": DeclarativeBlock,
            "DeviceHandle": DeviceHandle,
            "ExecutionSessionCheckReason": ExecutionSessionCheckReason,
            "FilePath": Annotated[Path | None, "FilePath"],
            "FolderPath": Annotated[Path | None, "FolderPath"],
            "History": _StubHistory(),
            "LogRecord": LogRecord,
            "ModeWorker": ModeWorker,
            "Plugin": _StubPlugin,
            "PluginError": PluginError,
            "RestoreContext": RestoreContext,
            "ScriptAdapterPlugin": ScriptAdapterPlugin,
            "ScriptConfigWorker": ScriptConfigWorker,
            "ScriptEntry": ScriptEntry,
            "ScriptSkip": ScriptSkip,
            "ScriptTypeDecl": ScriptTypeDecl,
            "ScriptViewWorker": ScriptViewWorker,
            "TagItem": TagItem,
            "TaskItem": TaskItem,
            "TaskMode": TaskMode,
            "TaskScriptItem": TaskScriptItem,
            "TaskUserItem": TaskUserItem,
            "Trigger": Trigger,
            "UiSection": UiSection,
            "UiVisibility": UiVisibility,
            "UserEntry": UserEntry,
            "UserExpander": UserExpander,
            "Virtual": Any,
            "collection": collection,
            "encrypted": encrypted,
            "plugin_route": plugin_route,
            "select": select,
            "trigger": trigger,
            "trigger_field": trigger_field,
            "ui": ui,
            "ui_visibility": ui_visibility,
            "virtual_field": virtual_field,
        }
    )

    utils_mod = types.ModuleType("auto_mas_core.utils")
    utils_mod.__dict__.update(
        {
            "ProcessInfo": ProcessInfo,
            "ProcessManager": FakeProcessManager,
            "ProcessResult": ProcessResult,
            "ProcessRunner": _StubProcessRunner,
            "get_logger": lambda name: _StubLogger(name),
            "sanitize_log_message": lambda text: text,
        }
    )

    notify_mod = types.ModuleType("auto_mas_core.notify")
    notify_mod.__dict__.update(
        {
            "NotificationImage": NotificationImage,
            "Notify": _StubNotify(),
            "NotifyPayload": NotifyPayload,
            "TaskResultReport": TaskResultReport,
            "image_reference": image_reference,
        }
    )

    host_mod = types.ModuleType("auto_mas_core.host")
    schema_mod = types.ModuleType("auto_mas_core.host.models_schema")
    schema_mod.__dict__.update(
        {
            "ComboBoxItem": ComboBoxItem,
            "ComboBoxOut": ComboBoxOut,
            "HistoryAttachmentInput": HistoryAttachmentInput,
            "HistoryStatus": HistoryStatus,
            "HistoryWrite": HistoryWrite,
        }
    )

    log_flow_mod = types.ModuleType("auto_mas_core.log_flow")
    log_flow_mod.__dict__.update(
        {
            "Node": Node,
            "NodeDisplayStatus": NodeDisplayStatus,
        }
    )

    exec_session_mod = types.ModuleType("auto_mas_core.execution_session")
    exec_session_mod.__dict__["is_worker"] = lambda: False

    cfg_utils_mod = types.ModuleType("auto_mas_core.host.utils_common_config")
    cfg_utils_mod.__dict__["archive"] = _StubArchive

    models_task_mod = types.ModuleType("auto_mas_core.host.models_task")
    models_task_mod.__dict__.update(
        {
            "TaskItem": TaskItem,
            "TaskMode": TaskMode,
            "TaskScriptItem": TaskScriptItem,
            "TaskUserItem": TaskUserItem,
            "LogRecord": LogRecord,
        }
    )

    adapters_mod = types.ModuleType("auto_mas_core.adapters")
    adapters_script_mod = types.ModuleType("auto_mas_core.adapters.script")
    adapters_script_mod.__dict__.update(
        {
            "ExecutionSessionCheckContext": ExecutionSessionCheckContext,
            "ExecutionSessionCheckReason": ExecutionSessionCheckReason,
            "ScriptAdapterPlugin": ScriptAdapterPlugin,
            "ScriptTypeDecl": ScriptTypeDecl,
        }
    )

    sys.modules["auto_mas_core"] = root
    sys.modules["auto_mas_core.adapters"] = adapters_mod
    sys.modules["auto_mas_core.adapters.script"] = adapters_script_mod
    sys.modules["auto_mas_core.utils"] = utils_mod
    sys.modules["auto_mas_core.notify"] = notify_mod
    sys.modules["auto_mas_core.host"] = host_mod
    sys.modules["auto_mas_core.host.models_schema"] = schema_mod
    sys.modules["auto_mas_core.log_flow"] = log_flow_mod
    sys.modules["auto_mas_core.execution_session"] = exec_session_mod
    sys.modules["auto_mas_core.host.models_task"] = models_task_mod
    sys.modules["auto_mas_core.host.utils_common_config"] = cfg_utils_mod
