"""L1：MaaNikki 运行会话深模块、安装校验、实例枚举与 GUI 启动。"""

from __future__ import annotations

import asyncio
import io
import re
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

import httpx
from auto_mas_core.utils import (
    ProcessInfo,
    ProcessManager,
    ProcessResult,
    ProcessRunner,
    get_logger,
    sanitize_log_message,
)

from .contract import (
    DEFAULT_EXE_NAME,
    IMAGE_MIME_BY_SUFFIX,
    LOGGER_NAME,
    LOGS_PATH,
    MAX_NOTIFICATION_IMAGE_BYTES,
    MAX_NOTIFICATION_IMAGES,
    NOTIFICATION_IMAGE_SUFFIXES,
    STATE_PATH,
    ContractError,
    ControlInfo,
    InstanceRuntimeState,
    RunReport,
    RuntimeLogEntry,
    build_autostart_args,
    build_list_instances_args,
    detect_unsupported_cli_flag,
    format_upgrade_hint,
    parse_instance_list,
    parse_logs_delta,
    parse_maa_state,
    sanitize_notification_image_id,
)

logger = get_logger(LOGGER_NAME)

DEFAULT_HOOK_TIMEOUT_SECONDS = 600.0
MAX_HOOK_OUTPUT_CHARS = 32_000
_ANSI_ESCAPE_RE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
)

ClockFn = Callable[[], float]
SleepFn = Callable[[float], Awaitable[None]]
LogCallback = Callable[[tuple[RuntimeLogEntry, ...]], Awaitable[None]]
StateCallback = Callable[[InstanceRuntimeState], Awaitable[None]]
ProcessManagerFactory = Callable[[], ProcessManager]
HttpClientFactory = Callable[[], httpx.AsyncClient]
HookProcessRunner = Callable[..., Awaitable[ProcessResult]]


class SessionError(RuntimeError):
    """MaaNikki 会话启动、安装校验或契约读取失败。"""


class _ManagedProcess(Protocol):
    """供会话层与测试替身共享的最小 ProcessManager 契约。"""

    @property
    def main_pid(self) -> int | None: ...

    @property
    def launched_process(self) -> asyncio.subprocess.Process | None: ...

    async def open_process(
        self,
        program: Path | str,
        *args: str,
        cwd: Path | None = None,
        target_process: ProcessInfo | None = None,
        stdin: int = asyncio.subprocess.DEVNULL,
        stdout: int = asyncio.subprocess.DEVNULL,
        stderr: int = asyncio.subprocess.DEVNULL,
        null_stream_to_pipe: bool = False,
        elevated: bool = False,
        breakaway: bool = False,
        owned: bool = True,
        env: dict[str, str] | None = None,
    ) -> None: ...

    async def search_process(
        self,
        target_process: ProcessInfo,
        timeout_seconds: float = 60.0,
        min_create_time: float | None = None,
        *,
        owned: bool = True,
    ) -> None: ...

    async def is_running(self) -> bool: ...

    async def kill(self) -> None: ...

    async def clear(self) -> None: ...


@dataclass(frozen=True)
class SessionConfig:
    """单次 MaaNikki ``--autostart`` 运行会话的不可变参数。"""

    exe_path: Path
    instance_name: str
    control_path: Path
    report_path: Path
    elevated: bool = False
    kill_on_cancel: bool = True
    poll_interval_seconds: float = 2.0
    startup_control_timeout_seconds: float = 30.0
    run_timeout_seconds: float = 3600.0
    stall_timeout_seconds: float = 900.0
    graceful_stop_timeout_seconds: float = 20.0


@dataclass(frozen=True)
class SessionResult:
    """单次 MaaNikki 会话结束后的强类型结果。"""

    report: RunReport | None
    return_code: int | None
    control_info: ControlInfo | None
    failure_kind: str | None
    failure_reason: str | None
    stop_requested: bool
    logs_seen: int


@dataclass(frozen=True)
class DiagnosticImage:
    """待附带进通知的诊断截图快照（已通过路径边界与大小校验）。"""

    image_id: str
    label: str
    data: bytes
    mime_type: str
    source_path: Path


@dataclass(frozen=True)
class HookRunResult:
    """单次账号前置/后置自定义钩子脚本执行结果。"""

    status: Literal["success", "failed", "timeout", "cancelled"]
    returncode: int | None
    stdout: str
    stderr: str
    elapsed_seconds: float
    message: str


def _default_process_manager() -> ProcessManager:
    return ProcessManager(reseek_target=False)


def _default_http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(5.0), trust_env=False)


def _normalize_exe_name(exe_name: str) -> str:
    cleaned = exe_name.strip()
    if not cleaned:
        raise SessionError("可执行文件名不能为空")
    if (
        "/" in cleaned
        or "\\" in cleaned
        or ".." in cleaned
        or Path(cleaned).name != cleaned
    ):
        raise SessionError(f"可执行文件名不能包含路径分隔符: {exe_name!r}")
    return cleaned


def validate_installation(
    *,
    install_dir: Path | str | None,
    exe_name: str = DEFAULT_EXE_NAME,
) -> Path:
    """校验 MaaNikki 安装目录与可执行文件并返回完整路径。

    Args:
        install_dir: 安装根目录。
        exe_name: 可执行文件名，默认 ``MaaNikki.exe``。

    Returns:
        已确认存在的 MaaNikki 可执行文件路径。

    Raises:
        SessionError: 目录未配置、不存在或可执行文件缺失。
    """
    if install_dir is None or not str(install_dir).strip():
        raise SessionError("未配置 MaaNikki 安装目录")
    root = Path(install_dir)
    if not root.is_dir():
        raise SessionError(f"MaaNikki 安装目录不存在: {root}")
    safe_exe = _normalize_exe_name(exe_name)
    exe_path = root / safe_exe
    if not exe_path.is_file():
        raise SessionError(f"未找到 MaaNikki 可执行文件: {exe_path}")
    return exe_path


def check_installation_hints(*, install_dir: Path) -> tuple[str, ...]:
    """检查公开目录标识并给出非阻断提示（绝不读取任何私有账本）。"""
    hints: list[str] = []
    if not (install_dir / "interface.json").is_file():
        hints.append(
            f"未在安装目录检测到 interface.json（{install_dir}），"
            "请确认选择 MaaNikki 安装根目录"
        )
    return tuple(hints)


def _default_discovery_candidates() -> tuple[Path, ...]:
    home = Path.home()
    candidates: list[Path] = [
        home / "MaaNikki",
        home / "Desktop" / "MaaNikki",
        home / "Downloads" / "MaaNikki",
    ]
    if sys.platform == "win32":
        for drive in ("D", "C", "E", "F"):
            candidates.extend(
                (
                    Path(f"{drive}:/Game/MaaNikki"),
                    Path(f"{drive}:/Games/MaaNikki"),
                    Path(f"{drive}:/MaaNikki"),
                )
            )
    return tuple(candidates)


def expand_discovery_roots_from_paths(
    paths: Sequence[Path | str | None],
) -> tuple[Path, ...]:
    """从游戏管理条目路径推导候选 MaaNikki 安装目录（优先自身目录，其次同级 ``MaaNikki``）。"""
    roots: list[Path] = []
    seen: set[Path] = set()

    def _add(candidate: Path) -> None:
        if candidate not in seen:
            seen.add(candidate)
            roots.append(candidate)

    for raw in paths:
        if raw is None or not str(raw).strip():
            continue
        path = Path(str(raw).strip())
        base = path if path.suffix == "" and path.is_dir() else path.parent
        _add(base)
        for ancestor in list(base.parents)[:2]:
            _add(ancestor / "MaaNikki")
    return tuple(roots)


def discover_installation(
    *,
    exe_name: str = DEFAULT_EXE_NAME,
    search_roots: Sequence[Path] | None = None,
    extra_roots: Sequence[Path] = (),
) -> Path | None:
    """只读探测常见路径或指定候选目录中的 MaaNikki 安装根目录（优先包含 ``interface.json``）。"""
    safe_exe = _normalize_exe_name(exe_name)
    candidates = (
        tuple(search_roots)
        if search_roots is not None
        else (*extra_roots, *_default_discovery_candidates())
    )
    fallback: Path | None = None
    seen: set[Path] = set()
    for raw in candidates:
        root = Path(raw)
        if root in seen:
            continue
        seen.add(root)
        try:
            if not root.is_dir() or not (root / safe_exe).is_file():
                continue
            if (root / "interface.json").is_file():
                return root
            if fallback is None:
                fallback = root
        except OSError:
            continue
    return fallback


def _strip_and_bound_output(raw: str, *, max_chars: int = MAX_HOOK_OUTPUT_CHARS) -> str:
    cleaned = sanitize_log_message(_ANSI_ESCAPE_RE.sub("", raw))
    if len(cleaned) <= max_chars:
        return cleaned
    return f"…（已截断前半输出）\n{cleaned[-max_chars:]}"


def build_hook_command(script_path: Path) -> list[str]:
    """按平台与后缀构造受支持的自定义钩子脚本执行命令。"""
    suffix = script_path.suffix.lower()
    if suffix == ".py":
        return [sys.executable, str(script_path)]
    if suffix == ".exe":
        return [str(script_path)]
    if suffix == ".js":
        return ["node", str(script_path)]
    if suffix == ".ps1":
        interpreter = "powershell.exe" if sys.platform == "win32" else "pwsh"
        return [
            interpreter,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script_path),
        ]
    if suffix in {".bat", ".cmd"}:
        if sys.platform != "win32":
            raise SessionError(f"当前平台不支持批处理脚本: {script_path.name}")
        return ["cmd.exe", "/c", str(script_path)]
    if suffix == ".sh":
        return ["/bin/bash" if sys.platform == "darwin" else "bash", str(script_path)]
    if suffix == ".zsh":
        return ["/bin/zsh" if sys.platform == "darwin" else "zsh", str(script_path)]
    if sys.platform != "win32" and not suffix:
        try:
            with script_path.open("rb") as stream:
                if stream.read(2) == b"#!":
                    return [str(script_path.resolve())]
        except OSError as exc:
            raise SessionError(f"无法读取钩子脚本 {script_path}: {exc}") from exc
    raise SessionError(
        f"不支持的钩子脚本类型: {script_path.name}"
        "（支持 .py / .ps1 / .bat / .cmd / .sh / .zsh / .js / .exe）"
    )


async def run_hook_script(
    *,
    script_path: Path,
    label: str,
    timeout_seconds: float = DEFAULT_HOOK_TIMEOUT_SECONDS,
    clock: ClockFn | None = None,
    process_runner: HookProcessRunner | None = None,
) -> HookRunResult:
    """在取消保护下执行账号级自定义钩子脚本并返回脱敏结果。

    取消信号（``asyncio.CancelledError``）会清理进程树后继续上抛，不被吞没。
    """
    timer: ClockFn = clock or time.monotonic
    if not script_path.is_file():
        return HookRunResult(
            status="failed",
            returncode=None,
            stdout="",
            stderr="",
            elapsed_seconds=0.0,
            message=f"{label}脚本不存在: {script_path}",
        )
    try:
        command = build_hook_command(script_path)
    except SessionError as exc:
        return HookRunResult(
            status="failed",
            returncode=None,
            stdout="",
            stderr="",
            elapsed_seconds=0.0,
            message=str(exc),
        )

    runner: HookProcessRunner = process_runner or ProcessRunner.run_process
    started_at = timer()
    try:
        result = await runner(
            command[0],
            *command[1:],
            cwd=script_path.parent,
            timeout=timeout_seconds,
            kill_tree_on_cancel=True,
        )
    except asyncio.CancelledError:
        raise
    except TimeoutError:
        elapsed = max(0.0, timer() - started_at)
        return HookRunResult(
            status="timeout",
            returncode=None,
            stdout="",
            stderr="",
            elapsed_seconds=elapsed,
            message=f"{label}执行超时（>{timeout_seconds:g}s）",
        )
    except (OSError, RuntimeError) as exc:
        elapsed = max(0.0, timer() - started_at)
        return HookRunResult(
            status="failed",
            returncode=None,
            stdout="",
            stderr="",
            elapsed_seconds=elapsed,
            message=f"{label}启动或执行异常: {exc}",
        )

    elapsed = max(0.0, timer() - started_at)
    stdout = _strip_and_bound_output(result.stdout)
    stderr = _strip_and_bound_output(result.stderr)
    if result.returncode == 0:
        return HookRunResult(
            status="success",
            returncode=0,
            stdout=stdout,
            stderr=stderr,
            elapsed_seconds=elapsed,
            message=f"{label}执行成功（返回码 0，用时 {elapsed:.1f}s）",
        )
    return HookRunResult(
        status="failed",
        returncode=result.returncode,
        stdout=stdout,
        stderr=stderr,
        elapsed_seconds=elapsed,
        message=f"{label}执行失败（返回码 {result.returncode}，用时 {elapsed:.1f}s）",
    )


_JPEG_QUALITY_PRIMARY = 85
_JPEG_QUALITY_FALLBACK = 72
_COMPRESS_MAX_EDGES = (1920, 1600, 1280, 960)


def _compress_oversized_image(
    file_path: Path,
    *,
    max_bytes: int,
) -> tuple[bytes, str] | None:
    """将超出体积上限的高分辨率截图缩放并转码为 JPEG（质量 85，与宿主口径一致）。"""
    try:
        from PIL import Image
    except ImportError:
        logger.warning(f"Pillow 未安装，无法压缩超限诊断截图，跳过: {file_path}")
        return None
    try:
        with Image.open(file_path) as opened:
            rgba = opened.convert("RGBA")
            background = Image.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.split()[3])
            base_rgb = background
    except Exception as exc:
        logger.warning(f"打开超限诊断截图失败，跳过压缩: {file_path}: {exc}")
        return None

    attempts: list[tuple[int, int]] = [
        (edge, _JPEG_QUALITY_PRIMARY) for edge in _COMPRESS_MAX_EDGES
    ]
    attempts.append((_COMPRESS_MAX_EDGES[-1], _JPEG_QUALITY_FALLBACK))
    for max_edge, quality in attempts:
        candidate = base_rgb.copy()
        if max(candidate.size) > max_edge:
            candidate.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        try:
            candidate.save(buf, format="JPEG", quality=quality, optimize=True)
        except Exception as exc:
            logger.warning(f"JPEG 压缩诊断截图失败，跳过: {file_path}: {exc}")
            return None
        payload = buf.getvalue()
        if 0 < len(payload) <= max_bytes:
            logger.info(
                f"诊断截图超限已自动压缩转码: {file_path.name} -> "
                f"{candidate.size[0]}x{candidate.size[1]} JPEG ({len(payload)} 字节)"
            )
            return payload, "image/jpeg"
    logger.warning(
        f"诊断截图经缩放与 JPEG 压缩后仍超过上限（>{max_bytes} 字节），跳过: {file_path}"
    )
    return None


def collect_diagnostic_images(
    *,
    diagnostics_dir: str | Path,
    install_dir: Path,
    image_id_prefix: str,
    limit: int = MAX_NOTIFICATION_IMAGES,
    max_bytes: int = MAX_NOTIFICATION_IMAGE_BYTES,
) -> tuple[DiagnosticImage, ...]:
    """从 ``RunReport.diagnostics_dir`` 选取最新错误截图并控制数量与体积。

    仅读取报告公开声明的诊断目录，越界软链、空文件、超限文件与读取失败均记告警并跳过。
    """
    if limit <= 0:
        return ()
    raw_dir = Path(diagnostics_dir)
    candidate_dir = raw_dir if raw_dir.is_absolute() else install_dir / raw_dir
    try:
        resolved_root = candidate_dir.resolve(strict=True)
    except OSError as exc:
        logger.warning(f"诊断目录不存在或不可访问，跳过截图附带: {candidate_dir}: {exc}")
        return ()
    if not resolved_root.is_dir():
        logger.warning(f"诊断路径不是目录，跳过截图附带: {resolved_root}")
        return ()

    candidates: list[tuple[int, str, Path]] = []
    try:
        entries = list(resolved_root.rglob("*"))
    except OSError as exc:
        logger.warning(f"扫描诊断目录失败，跳过截图附带: {resolved_root}: {exc}")
        return ()

    for path in entries:
        if path.suffix.lower() not in NOTIFICATION_IMAGE_SUFFIXES:
            continue
        try:
            resolved_file = path.resolve(strict=True)
            if not resolved_file.is_relative_to(resolved_root):
                logger.warning(f"跳过越界诊断截图路径: {path}")
                continue
            stat = resolved_file.stat()
            if not resolved_file.is_file():
                continue
        except OSError as exc:
            logger.warning(f"读取诊断截图属性失败，跳过: {path}: {exc}")
            continue
        candidates.append((stat.st_mtime_ns, resolved_file.name, resolved_file))

    if not candidates:
        return ()

    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    selected: list[DiagnosticImage] = []
    for _mtime, name, file_path in candidates:
        if len(selected) >= limit:
            break
        try:
            size = file_path.stat().st_size
            if size <= 0:
                logger.warning(f"跳过空的诊断截图文件: {file_path}")
                continue
            if size > max_bytes:
                compressed = _compress_oversized_image(file_path, max_bytes=max_bytes)
                if compressed is None:
                    continue
                data, mime_type = compressed
            else:
                data = file_path.read_bytes()
                mime_type = IMAGE_MIME_BY_SUFFIX[file_path.suffix.lower()]
        except OSError as exc:
            logger.warning(f"读取诊断截图内容失败，跳过: {file_path}: {exc}")
            continue
        index = len(selected) + 1
        selected.append(
            DiagnosticImage(
                image_id=sanitize_notification_image_id(
                    f"{image_id_prefix}-diag-{index}"
                ),
                label=f"错误截图：{name}",
                data=data,
                mime_type=mime_type,
                source_path=file_path,
            )
        )
    selected.reverse()
    return tuple(selected)


async def list_instances(
    *,
    exe_path: Path,
    timeout_seconds: float = 15.0,
    process_manager_factory: ProcessManagerFactory | None = None,
) -> tuple[str, ...]:
    """调用 MaaNikki ``--list-instances`` 公开 CLI 获取实例名称列表。

    Args:
        exe_path: MaaNikki 可执行文件路径。
        timeout_seconds: 枚举超时时间（秒）。
        process_manager_factory: 可选 ``ProcessManager`` 工厂，供测试注入替身。

    Returns:
        保序且唯一的实例名称元组。

    Raises:
        SessionError: 启动失败、超时、非零退出码或 stdout 契约非法。
    """
    if not exe_path.is_file():
        raise SessionError(f"未找到 MaaNikki 可执行文件: {exe_path}")
    factory = process_manager_factory or _default_process_manager
    manager: _ManagedProcess = factory()
    args = build_list_instances_args()
    try:
        await manager.open_process(
            exe_path,
            *args,
            cwd=exe_path.parent,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            owned=True,
        )
        proc = manager.launched_process
        if proc is None:
            raise SessionError("无法取得 --list-instances 子进程句柄")
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(),
                timeout=timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            raise SessionError(
                f"调用 --list-instances 超时（>{timeout_seconds:g}s）"
            ) from exc
        if proc.returncode != 0:
            err_text = stderr_bytes.decode("utf-8", errors="replace").strip()
            out_text = stdout_bytes.decode("utf-8", errors="replace").strip()
            combined = "\n".join(part for part in (err_text, out_text) if part)
            detail = sanitize_log_message(combined) if combined else "无错误输出"
            if detect_unsupported_cli_flag(combined, flag="--list-instances"):
                raise SessionError(
                    format_upgrade_hint(flag="--list-instances", detail=detail)
                )
            raise SessionError(
                f"--list-instances 返回异常退出码 {proc.returncode}: {detail}"
            )
        try:
            return parse_instance_list(stdout_bytes)
        except ContractError as exc:
            raise SessionError(
                format_upgrade_hint(flag="--list-instances", detail=str(exc))
            ) from exc
    finally:
        try:
            if await manager.is_running():
                await manager.kill()
            else:
                await manager.clear()
        except Exception as exc:
            logger.warning(f"清理 --list-instances 进程失败: {exc}")


async def launch_gui(
    *,
    exe_path: Path,
    elevated: bool = False,
    process_manager_factory: ProcessManagerFactory | None = None,
) -> ProcessManager:
    """通过 ``ProcessManager`` 启动 MaaNikki 桌面端用于配置或只读查看。

    Args:
        exe_path: MaaNikki 可执行文件路径。
        elevated: 是否以管理员权限启动。
        process_manager_factory: 可选 ``ProcessManager`` 工厂。

    Returns:
        已开始跟踪 MaaNikki 进程的管理器实例。
    """
    if not exe_path.is_file():
        raise SessionError(f"未找到 MaaNikki 可执行文件: {exe_path}")
    factory = process_manager_factory or _default_process_manager
    manager = factory()
    target = (
        ProcessInfo(name=exe_path.name, exe=str(exe_path)) if elevated else None
    )
    await manager.open_process(
        exe_path,
        cwd=exe_path.parent,
        target_process=target,
        elevated=elevated,
        owned=True,
    )
    logger.info(f"已启动 MaaNikki 桌面端: {exe_path}")
    return manager


class MaaNikkiSession:
    """管理单次 MaaNikki ``--autostart`` 生命周期、轮询监控与安全停机。"""

    def __init__(
        self,
        config: SessionConfig,
        *,
        on_logs: LogCallback | None = None,
        on_state: StateCallback | None = None,
        clock: ClockFn | None = None,
        sleep: SleepFn | None = None,
        process_manager_factory: ProcessManagerFactory | None = None,
        http_client_factory: HttpClientFactory | None = None,
    ) -> None:
        """初始化会话依赖与运行态属性，避免隐式全局状态。"""
        self._config = config
        self._on_logs = on_logs
        self._on_state = on_state
        self._clock: ClockFn = clock or time.monotonic
        self._sleep: SleepFn = sleep or asyncio.sleep
        self._process_factory: ProcessManagerFactory = (
            process_manager_factory or _default_process_manager
        )
        self._http_factory: HttpClientFactory = (
            http_client_factory or _default_http_client
        )
        self._manager: _ManagedProcess | None = None
        self._http: httpx.AsyncClient | None = None
        self._control: ControlInfo | None = None
        self._seen_log_ids: frozenset[str] = frozenset()
        self._last_state_signature: str | None = None
        self._last_progress_at: float = 0.0
        self._stop_requested: bool = False
        self._stop_http_sent: bool = False
        self._stop_reason: str | None = None
        self._closed: bool = False

    @property
    def control_info(self) -> ControlInfo | None:
        """返回已解析的本地控制信息（尚未就绪时为 ``None``）。"""
        return self._control

    async def run(self) -> SessionResult:
        """拉起 MaaNikki 并持续监控至退出、超时、停滞或取消。

        Returns:
            包含严格校验后的 :class:`RunReport` 或显式失败原因的结果对象。
        """
        cfg = self._config
        if not cfg.exe_path.is_file():
            raise SessionError(f"未找到 MaaNikki 可执行文件: {cfg.exe_path}")
        cfg.control_path.parent.mkdir(parents=True, exist_ok=True)
        cfg.report_path.parent.mkdir(parents=True, exist_ok=True)
        self._remove_stale_file(cfg.control_path, label="旧控制文件")
        self._remove_stale_file(cfg.report_path, label="旧运行报告")

        manager = self._process_factory()
        self._manager = manager
        self._http = self._http_factory()
        failure_kind: str | None = None
        failure_reason: str | None = None
        cancelled_exc: asyncio.CancelledError | None = None
        start_time = self._clock()
        self._last_progress_at = start_time
        run_deadline = start_time + cfg.run_timeout_seconds

        try:
            await self._launch(manager)
            early_exit = await self._wait_for_control(manager, run_deadline=run_deadline)
            if not early_exit and self._control is not None:
                failure_kind, failure_reason = await self._monitor_until_exit(
                    manager,
                    control=self._control,
                    run_deadline=run_deadline,
                )
        except asyncio.CancelledError as exc:
            cancelled_exc = exc
            failure_kind = "cancelled"
            failure_reason = "任务已取消"
            logger.info(f"收到取消信号，正在请求 MaaNikki 优雅停机: {cfg.instance_name}")
            await self._shield_stop(reason="任务取消")
        finally:
            await self._cleanup_resources()

        if cancelled_exc is not None:
            raise cancelled_exc

        return_code = self._read_return_code(manager)
        report = self._load_report(
            failure_kind=failure_kind,
            failure_reason=failure_reason,
        )
        if isinstance(report, tuple):
            parsed_report = None
            failure_kind, failure_reason = report
        else:
            parsed_report = report

        if (
            parsed_report is not None
            and return_code is not None
            and return_code != parsed_report.exit_code
        ):
            logger.warning(
                f"MaaNikki 进程退出码 ({return_code}) 与运行报告退出码 "
                f"({parsed_report.exit_code}) 不一致，按运行报告记录并告警"
            )

        return SessionResult(
            report=parsed_report,
            return_code=return_code,
            control_info=self._control,
            failure_kind=failure_kind,
            failure_reason=failure_reason,
            stop_requested=self._stop_requested,
            logs_seen=len(self._seen_log_ids),
        )

    async def stop(self, *, reason: str = "外部请求停止") -> bool:
        """通过回环 ``X-Stop-Token`` 请求 MaaNikki 优雅停机并等待退出。

        Args:
            reason: 停机原因日志说明。

        Returns:
            若进程在优雅停机窗口内退出则返回 ``True``，否则返回 ``False``。
        """
        if not self._stop_requested:
            self._stop_requested = True
            self._stop_reason = reason
            logger.info(
                f"正在停止 MaaNikki 实例「{self._config.instance_name}」: {reason}"
            )
        if not self._stop_http_sent:
            self._stop_http_sent = True
            if self._control is not None and self._http is not None:
                try:
                    response = await self._http.post(
                        self._control.stop_url,
                        headers=self._control.stop_headers(),
                    )
                    if response.status_code not in (200, 202, 204):
                        logger.warning(
                            f"MaaNikki stop-and-quit 返回异常状态码: {response.status_code}"
                        )
                except Exception as exc:
                    logger.warning(f"调用 MaaNikki stop-and-quit 失败: {exc}")
            else:
                logger.warning("尚未取得本地控制信息，跳过 HTTP 优雅停机直接等待或结束进程")
        return await self._wait_exit_or_kill()

    async def close(self) -> None:
        """幂等释放 HTTP 客户端、进程句柄与遗留控制文件。"""
        if self._closed:
            return
        self._closed = True
        await self._cleanup_resources()

    async def _launch(self, manager: _ManagedProcess) -> None:
        cfg = self._config
        args = build_autostart_args(
            instance_name=cfg.instance_name,
            control_file=cfg.control_path,
            run_report=cfg.report_path,
        )
        target = (
            ProcessInfo(name=cfg.exe_path.name, exe=str(cfg.exe_path))
            if cfg.elevated
            else None
        )
        logger.info(
            f"启动 MaaNikki 实例「{cfg.instance_name}」（提权={cfg.elevated}）: "
            f"{cfg.exe_path}"
        )
        await manager.open_process(
            cfg.exe_path,
            *args,
            cwd=cfg.exe_path.parent,
            target_process=target,
            null_stream_to_pipe=True,
            elevated=cfg.elevated,
            owned=True,
        )

    async def _wait_for_control(
        self, manager: _ManagedProcess, *, run_deadline: float
    ) -> bool:
        cfg = self._config
        control_deadline = min(
            run_deadline,
            self._clock() + cfg.startup_control_timeout_seconds,
        )
        while True:
            if cfg.control_path.is_file():
                try:
                    control = ControlInfo.from_file(cfg.control_path)
                except ContractError as exc:
                    if self._clock() >= control_deadline:
                        raise SessionError(
                            f"控制文件解析失败，请检查 MaaNikki 版本: {exc}"
                        ) from exc
                    logger.warning(f"控制文件尚未写完或暂不可解析，继续等待: {exc}")
                else:
                    self._control = control
                    self._last_progress_at = self._clock()
                    await self._rebind_elevated_pid(manager, control=control)
                    return False

            if not await manager.is_running():
                return True

            if self._clock() >= control_deadline:
                await self.stop(reason="等待控制文件超时")
                raise SessionError(
                    f"等待 MaaNikki 控制文件超时（>{cfg.startup_control_timeout_seconds:g}s）。"
                    f"{format_upgrade_hint(flag='--control-file')}"
                )
            await self._sleep(cfg.poll_interval_seconds)

    async def _rebind_elevated_pid(
        self, manager: _ManagedProcess, *, control: ControlInfo
    ) -> None:
        if not self._config.elevated:
            return
        if manager.main_pid == control.pid:
            return
        try:
            await manager.search_process(
                ProcessInfo(pid=control.pid),
                timeout_seconds=5.0,
                owned=True,
            )
            logger.info(f"已绑定提权 MaaNikki 控制进程 PID: {control.pid}")
        except Exception as exc:
            logger.warning(f"未能按控制文件 PID {control.pid} 重新绑定提权进程: {exc}")

    async def _monitor_until_exit(
        self,
        manager: _ManagedProcess,
        *,
        control: ControlInfo,
        run_deadline: float,
    ) -> tuple[str | None, str | None]:
        cfg = self._config
        while True:
            if not await manager.is_running():
                return None, None
            now = self._clock()
            if now >= run_deadline:
                reason = f"超过单次运行总超时（{cfg.run_timeout_seconds:g}s）"
                await self.stop(reason=reason)
                return "timeout", reason
            await self._poll_once(control=control, now=now)
            if self._clock() - self._last_progress_at >= cfg.stall_timeout_seconds:
                reason = f"超过停滞无响应超时（{cfg.stall_timeout_seconds:g}s）"
                await self.stop(reason=reason)
                return "stall", reason
            if not await manager.is_running():
                return None, None
            await self._sleep(cfg.poll_interval_seconds)

    async def _poll_once(self, *, control: ControlInfo, now: float) -> None:
        http = self._http
        if http is None:
            return
        progressed = False
        headers = control.stop_headers()
        try:
            state_resp = await http.get(
                f"{control.base_url}{STATE_PATH}",
                headers=headers,
            )
            if state_resp.status_code == 200:
                state = parse_maa_state(
                    state_resp.content, instance_id=control.instance_id
                )
                if state is not None and state.progress_signature != self._last_state_signature:
                    self._last_state_signature = state.progress_signature
                    progressed = True
                    if self._on_state is not None:
                        await self._on_state(state)
            else:
                logger.warning(f"轮询 {STATE_PATH} 返回状态码 {state_resp.status_code}")
        except (httpx.HTTPError, ContractError) as exc:
            logger.warning(f"轮询 MaaNikki 状态失败: {exc}")

        try:
            logs_resp = await http.get(
                f"{control.base_url}{LOGS_PATH}",
                headers=headers,
            )
            if logs_resp.status_code == 200:
                added, updated_seen = parse_logs_delta(
                    logs_resp.content,
                    instance_id=control.instance_id,
                    seen_ids=self._seen_log_ids,
                )
                if added:
                    self._seen_log_ids = updated_seen
                    progressed = True
                    sanitized = tuple(
                        RuntimeLogEntry(
                            entry_id=entry.entry_id,
                            timestamp=entry.timestamp,
                            level=entry.level,
                            message=sanitize_log_message(entry.message),
                        )
                        for entry in added
                    )
                    if self._on_logs is not None:
                        await self._on_logs(sanitized)
            else:
                logger.warning(f"轮询 {LOGS_PATH} 返回状态码 {logs_resp.status_code}")
        except (httpx.HTTPError, ContractError) as exc:
            logger.warning(f"轮询 MaaNikki 日志失败: {exc}")

        if progressed:
            self._last_progress_at = now

    async def _shield_stop(self, *, reason: str) -> None:
        while True:
            try:
                await self.stop(reason=reason)
                return
            except asyncio.CancelledError:
                continue
            except Exception as exc:
                logger.warning(f"取消收尾停止 MaaNikki 失败: {exc}")
                return

    async def _wait_exit_or_kill(self) -> bool:
        manager = self._manager
        if manager is None:
            return True
        deadline = self._clock() + self._config.graceful_stop_timeout_seconds
        while await manager.is_running():
            if self._clock() >= deadline:
                if self._config.kill_on_cancel:
                    logger.warning("MaaNikki 优雅停机超时，正在强制结束残留进程")
                    await manager.kill()
                else:
                    logger.warning("MaaNikki 优雅停机超时，按配置保留残留进程")
                return False
            await self._sleep(min(0.5, self._config.poll_interval_seconds))
        return True

    async def _cleanup_resources(self) -> None:
        http = self._http
        self._http = None
        if http is not None:
            try:
                await http.aclose()
            except Exception as exc:
                logger.warning(f"关闭 HTTP 客户端失败: {exc}")

        manager = self._manager
        if manager is not None:
            try:
                if await manager.is_running() and self._config.kill_on_cancel:
                    await manager.kill()
                else:
                    await manager.clear()
            except Exception as exc:
                logger.warning(f"清理 MaaNikki 进程管理器失败: {exc}")

        self._remove_stale_file(self._config.control_path, label="控制文件")

    def _remove_stale_file(self, path: Path, *, label: str) -> None:
        try:
            if path.exists():
                path.unlink()
        except OSError as exc:
            logger.warning(f"清理{label}失败 {path}: {exc}")

    def _read_return_code(self, manager: _ManagedProcess) -> int | None:
        proc = manager.launched_process
        return proc.returncode if proc is not None else None

    def _load_report(
        self,
        *,
        failure_kind: str | None,
        failure_reason: str | None,
    ) -> RunReport | tuple[str, str]:
        report_path = self._config.report_path
        if not report_path.is_file():
            reason = failure_reason or (
                "未生成运行报告。"
                f"{format_upgrade_hint(flag='--run-report')}，或检查崩溃日志"
            )
            return failure_kind or "missing_report", reason
        try:
            return RunReport.from_file(report_path)
        except ContractError as exc:
            return (
                "corrupt_report",
                f"运行报告 JSON 损坏或契约不匹配，请升级或检查 MaaNikki: {exc}",
            )
