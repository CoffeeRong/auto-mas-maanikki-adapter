"""L1：MaaNikki 运行会话深模块、安装校验、实例枚举与 GUI 启动。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx
from auto_mas_core.utils import (
    ProcessInfo,
    ProcessManager,
    get_logger,
    sanitize_log_message,
)

from .contract import (
    DEFAULT_EXE_NAME,
    LOGGER_NAME,
    LOGS_PATH,
    STATE_PATH,
    ContractError,
    ControlInfo,
    RunReport,
    RuntimeLogEntry,
    build_autostart_args,
    build_list_instances_args,
    parse_instance_list,
    parse_logs_delta,
    parse_maa_state,
)

logger = get_logger(LOGGER_NAME)

ClockFn = Callable[[], float]
SleepFn = Callable[[float], Awaitable[None]]
LogCallback = Callable[[tuple[RuntimeLogEntry, ...]], Awaitable[None]]
ProcessManagerFactory = Callable[[], ProcessManager]
HttpClientFactory = Callable[[], httpx.AsyncClient]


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
            detail = sanitize_log_message(err_text) if err_text else "无错误输出"
            raise SessionError(
                f"--list-instances 返回异常退出码 {proc.returncode}: {detail}"
            )
        try:
            return parse_instance_list(stdout_bytes)
        except ContractError as exc:
            raise SessionError(
                f"--list-instances 输出不符合契约，请升级或检查 MaaNikki: {exc}"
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
        clock: ClockFn | None = None,
        sleep: SleepFn | None = None,
        process_manager_factory: ProcessManagerFactory | None = None,
        http_client_factory: HttpClientFactory | None = None,
    ) -> None:
        """初始化会话依赖与运行态属性，避免隐式全局状态。"""
        self._config = config
        self._on_logs = on_logs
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
                    f"等待 MaaNikki 控制文件超时（>{cfg.startup_control_timeout_seconds:g}s），"
                    "请确认 MaaNikki 支持 --control-file 契约"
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
                "未生成运行报告（--run-report），请升级或检查 MaaNikki 版本及崩溃日志"
            )
            return failure_kind or "missing_report", reason
        try:
            return RunReport.from_file(report_path)
        except ContractError as exc:
            return (
                "corrupt_report",
                f"运行报告 JSON 损坏或契约不匹配，请升级或检查 MaaNikki: {exc}",
            )
