"""L3/L4：MaaNikki 任务展开器与三模式执行器（自动代理、配置编辑、只读查看）。"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol
from uuid import UUID, uuid4

from auto_mas_core import (
    AutoProxyWorker,
    DeviceHandle,
    History,
    LogRecord,
    ModeWorker,
    ScriptConfigWorker,
    ScriptSkip,
    ScriptViewWorker,
    TaskMode,
    TaskScriptItem,
    TaskUserItem,
    UserEntry,
    UserExpander,
)
from auto_mas_core.host.models_schema import HistoryStatus, HistoryWrite
from auto_mas_core.notify import Notify, NotifyPayload, TaskResultReport
from auto_mas_core.utils import ProcessManager, get_logger

from .config import MaaNikkiConfig, MaaNikkiUserConfig
from .contract import (
    HIGHLIGHT_LABELS,
    LOGGER_NAME,
    ContractError,
    PartialFailurePolicy,
    RunOutcome,
    RunReport,
    RuntimeLogEntry,
)
from .session import (
    ClockFn,
    LogCallback,
    MaaNikkiSession,
    ProcessManagerFactory,
    SessionConfig,
    SessionError,
    SessionResult,
    SleepFn,
    launch_gui,
    validate_installation,
)

logger = get_logger(LOGGER_NAME)


class _SessionRunner(Protocol):
    async def run(self) -> SessionResult: ...

    async def stop(self, *, reason: str = ...) -> bool: ...

    async def close(self) -> None: ...


class _HistoryWriter(Protocol):
    async def record(self, record: HistoryWrite) -> object: ...


class _Notifier(Protocol):
    def user_target(self, user_config: object) -> object: ...

    async def dispatch_task_notification(
        self,
        payload: NotifyPayload,
        targets: list[object],
        *,
        task_info: object | None = None,
    ) -> object: ...

    async def push_proxy_result(
        self,
        *,
        title: str,
        report: TaskResultReport,
        task_info: object | None = None,
    ) -> object: ...


_MANUAL_CANCEL_SUMMARY = "任务已被用户手动中止"


def _normalize_cancel_summary(message: str) -> str:
    """将停机协议原文归一为友好提示，同时保留具体业务原因。"""
    cleaned = message.strip()
    lowered = cleaned.lower()
    if not cleaned or "stop-and-quit" in lowered or "stop_and_quit" in lowered:
        return _MANUAL_CANCEL_SUMMARY
    return cleaned


SessionFactory = Callable[[SessionConfig, LogCallback], _SessionRunner]
NowFn = Callable[[], datetime]
GuiLauncher = Callable[..., Awaitable[ProcessManager]]


@dataclass(frozen=True)
class _AttemptDecision:
    should_retry: bool
    consume_budget: bool
    final_status: str | None
    summary: str
    counts_as_restart: bool = False
    counts_as_partial_retry: bool = False


def _default_now() -> datetime:
    return datetime.now().astimezone()


def _default_session_factory(
    config: SessionConfig,
    on_logs: LogCallback,
) -> MaaNikkiSession:
    return MaaNikkiSession(config, on_logs=on_logs)


def _format_log_entry(entry: RuntimeLogEntry) -> str:
    prefix = f"[{entry.timestamp}] " if entry.timestamp else ""
    level = f"[{entry.level.upper()}] " if entry.level else ""
    return f"{prefix}{level}{entry.message}\n"


def _evaluate_attempt(
    result: SessionResult,
    *,
    partial_policy: PartialFailurePolicy,
    restarts_used: int,
    partial_retries_used: int,
    retries_remaining: int,
    last_failed_signature: str | None,
) -> tuple[_AttemptDecision, str | None]:
    """按冻结重试矩阵决定继续重试还是结束当前账号。"""
    if result.failure_kind == "cancelled":
        return (
            _AttemptDecision(
                should_retry=False,
                consume_budget=False,
                final_status="已取消",
                summary=_normalize_cancel_summary(result.failure_reason or ""),
            ),
            last_failed_signature,
        )

    report = result.report
    if report is None:
        can_retry = retries_remaining > 0 and result.failure_kind != "corrupt_report"
        return (
            _AttemptDecision(
                should_retry=can_retry,
                consume_budget=True,
                final_status=None if can_retry else "异常",
                summary=result.failure_reason or "MaaNikki 未返回有效运行报告",
            ),
            last_failed_signature,
        )

    if report.outcome is RunOutcome.CANCELLED:
        return (
            _AttemptDecision(
                should_retry=False,
                consume_budget=False,
                final_status="已取消",
                summary=_normalize_cancel_summary(report.message),
            ),
            last_failed_signature,
        )

    if report.outcome is RunOutcome.SUCCEEDED:
        note = report.message or "任务执行完成"
        if report.has_giant_meteor:
            note = f"{note}（{HIGHLIGHT_LABELS['giant_meteor_found']}）"
        return (
            _AttemptDecision(
                should_retry=False,
                consume_budget=False,
                final_status="完成",
                summary=note,
            ),
            last_failed_signature,
        )

    if report.outcome is RunOutcome.RESTART_REQUIRED:
        if restarts_used < 1:
            return (
                _AttemptDecision(
                    should_retry=True,
                    consume_budget=False,
                    final_status=None,
                    summary="客户端要求重启更新，不扣除重试次数自动重拉 1 次",
                    counts_as_restart=True,
                ),
                last_failed_signature,
            )
        return (
            _AttemptDecision(
                should_retry=False,
                consume_budget=False,
                final_status="异常",
                summary="MaaNikki 连续要求重启客户端，已停止重试",
            ),
            last_failed_signature,
        )

    if report.outcome is RunOutcome.PARTIAL:
        if partial_policy is PartialFailurePolicy.WARN_AND_PASS:
            return (
                _AttemptDecision(
                    should_retry=False,
                    consume_budget=False,
                    final_status="完成",
                    summary=f"部分任务未完成（按策略告警通过）：{report.message}",
                ),
                last_failed_signature,
            )
        if partial_policy is PartialFailurePolicy.RETRY_ONCE and (
            partial_retries_used < 1 and retries_remaining > 0
        ):
            return (
                _AttemptDecision(
                    should_retry=True,
                    consume_budget=True,
                    final_status=None,
                    summary=f"部分任务未完成，执行一次补跑重试：{report.message}",
                    counts_as_partial_retry=True,
                ),
                last_failed_signature,
            )
        return (
            _AttemptDecision(
                should_retry=False,
                consume_budget=False,
                final_status="异常",
                summary=f"部分任务未完成：{report.message}",
            ),
            last_failed_signature,
        )

    signature = report.failure_signature()
    if last_failed_signature == signature:
        return (
            _AttemptDecision(
                should_retry=False,
                consume_budget=False,
                final_status="异常",
                summary=f"相同失败原因重复出现，直接收口：{report.message}",
            ),
            signature,
        )
    can_retry = retries_remaining > 0
    return (
        _AttemptDecision(
            should_retry=can_retry,
            consume_budget=True,
            final_status=None if can_retry else "异常",
            summary=report.message or "MaaNikki 执行失败",
        ),
        signature,
    )


async def _append_phase_log(
    user: TaskUserItem,
    *,
    phase: str,
    status: str,
    lines: list[str],
    started_at: datetime,
) -> LogRecord:
    """使用 5.10.0b4 新版 ``logs.add(LogRecord, payload=...)`` 集合接口提交阶段日志。"""
    uid = user.logs.add(
        LogRecord,
        payload={
            "info": {
                "phase": phase,
                "status": status,
                "content": list(lines),
                "start_time": started_at,
            }
        },
    )
    await user.logs.commit()
    return user.logs[uid]


class MaaNikkiExpander(UserExpander[MaaNikkiConfig]):
    """L3：校验 MaaNikki 安装目录、准入账号并派发各模式 L4 执行器。"""

    def __init__(
        self,
        script: TaskScriptItem,
        config: MaaNikkiConfig,
        *,
        device: DeviceHandle | None = None,
        session_factory: SessionFactory | None = None,
        history_writer: _HistoryWriter | None = None,
        notifier: _Notifier | None = None,
        now_fn: NowFn | None = None,
        clock: ClockFn | None = None,
        sleep: SleepFn | None = None,
        temp_root: Path | None = None,
        gui_launcher: GuiLauncher | None = None,
        process_manager_factory: ProcessManagerFactory | None = None,
    ) -> None:
        """绑定托管节点、配置与可选测试替身依赖，显式初始化全部属性。"""
        super().__init__(script, config, device=device)
        self._history_writer: _HistoryWriter | None = history_writer
        self._notifier: _Notifier | None = notifier
        self._now_fn: NowFn = now_fn or _default_now
        self._clock: ClockFn | None = clock
        self._sleep: SleepFn | None = sleep
        self._temp_root: Path | None = temp_root
        self._gui_launcher: GuiLauncher = gui_launcher or launch_gui
        self._process_factory: ProcessManagerFactory | None = process_manager_factory
        self._session_factory: SessionFactory = (
            session_factory or self._build_default_session
        )
        self._exe_path: Path | None = None
        self._started_at: datetime | None = None
        self._user_summaries: dict[UUID, str] = {}
        self._user_details: dict[UUID, tuple[str, ...]] = {}

    def _build_default_session(
        self, config: SessionConfig, on_logs: LogCallback
    ) -> MaaNikkiSession:
        return MaaNikkiSession(
            config,
            on_logs=on_logs,
            clock=self._clock,
            sleep=self._sleep,
            process_manager_factory=self._process_factory,
        )

    @property
    def exe_path(self) -> Path | None:
        """返回 ``check()`` 已校验的 MaaNikki 可执行文件路径。"""
        return self._exe_path

    def record_user_summary(
        self,
        user_uid: UUID,
        *,
        summary: str,
        details: tuple[str, ...] = (),
    ) -> None:
        """记录单个账号的结算摘要与结构化要点，供托管报告汇总。"""
        self._user_summaries[user_uid] = summary
        if details:
            self._user_details[user_uid] = details

    def can_run_user(self, entry: UserEntry) -> bool:
        """自动代理模式下同时核对启用开关与 ``remained_day != 0``（-1 为无限）。"""
        if self.task_info.info.mode != TaskMode.AUTO_PROXY:
            return True
        if isinstance(entry, MaaNikkiUserConfig):
            return entry.info.enabled and entry.info.remained_day != 0
        return super().can_run_user(entry)

    async def check(self) -> str | ScriptSkip | None:
        """校验托管级安装目录与可执行文件完整性。"""
        try:
            self._exe_path = validate_installation(
                install_dir=self.script_config.info.install_dir,
                exe_name=self.script_config.info.exe_name,
            )
        except SessionError as exc:
            return str(exc)
        return None

    async def prepare(self) -> None:
        """记录托管开始时间，供最终代理结果通知使用。"""
        self._started_at = self._now_fn()

    async def finish(self) -> None:
        """无论正常结束、异常还是手动取消，均在取消保护窗口内推送托管级结果报告。"""
        if self.task_info.info.mode != TaskMode.AUTO_PROXY:
            return
        users = tuple(self.script_info.users.values())
        if not users:
            return
        finished_at = self._now_fn()
        started_at = self._started_at or finished_at
        cancelled = bool(self.cancelled) or self.task_info.info.status == "cancelled"

        completed = 0
        skipped = 0
        rows: list[str] = []
        for user in users:
            status = user.info.status
            if cancelled and status in ("等待", "运行"):
                status = "已取消"
            if status == "完成":
                completed += 1
            elif status == "跳过":
                skipped += 1
            name = user.info.name or str(user.uid)
            summary = self._user_summaries.get(user.uid)
            if not summary and status == "已取消":
                summary = _MANUAL_CANCEL_SUMMARY
            rows.append(
                f"{name}：{status} - {summary}" if summary else f"{name}：{status}"
            )
            details = self._user_details.get(user.uid, ())
            if details:
                user.set_completion_details(details)
                rows.extend(details)

        uncompleted = len(users) - completed - skipped
        result_text = "\n".join(rows)
        script_name = self.script_info.info.name or "MaaNikki"
        if result_text:
            existing_log = self.script_info.current.log
            self.script_info.current.log = (
                f"{existing_log}\n{result_text}" if existing_log else result_text
            )
            await self.script_info.commit()

        title = f"{finished_at:%m-%d} | {script_name}的自动代理任务报告"
        report = TaskResultReport.from_message(
            {
                "title": "自动代理任务报告",
                "script_name": script_name,
                "start_time": started_at.strftime("%Y-%m-%d %H:%M:%S"),
                "end_time": finished_at.strftime("%Y-%m-%d %H:%M:%S"),
                "completed_count": completed,
                "uncompleted_count": uncompleted,
                "result": result_text,
            }
        )
        notifier = self._notifier or Notify
        try:
            await notifier.push_proxy_result(
                title=title,
                report=report,
                task_info=self.task_info,
            )
        except Exception as exc:
            logger.warning(f"推送 MaaNikki 通知失败: {exc}")

    def build_worker(
        self,
        user: TaskUserItem,
        config: UserEntry | None,
        *,
        device: DeviceHandle | None = None,
    ) -> ModeWorker:
        """按当前任务模式构造匹配的 L4 执行器。"""
        mode = self.task_info.info.mode
        if mode is TaskMode.AUTO_PROXY:
            return MaaNikkiAutoProxyWorker(
                self,
                user,
                config,
                device=device,
                session_factory=self._session_factory,
                history_writer=self._history_writer,
                notifier=self._notifier,
                now_fn=self._now_fn,
                temp_root=self._temp_root,
            )
        if mode is TaskMode.SCRIPT_CONFIG:
            return MaaNikkiScriptConfigWorker(
                self,
                user,
                config,
                device=device,
                gui_launcher=self._gui_launcher,
                now_fn=self._now_fn,
                sleep=self._sleep,
                process_manager_factory=self._process_factory,
            )
        if mode is TaskMode.SCRIPT_VIEW:
            return MaaNikkiScriptViewWorker(
                self,
                user,
                config,
                device=device,
                gui_launcher=self._gui_launcher,
                now_fn=self._now_fn,
                sleep=self._sleep,
                process_manager_factory=self._process_factory,
            )
        raise ValueError(f"MaaNikki 不支持的任务模式: {mode}")


class MaaNikkiAutoProxyWorker(AutoProxyWorker):
    """L4：自动代理执行器，负责重试矩阵、阶段日志、历史归档与取消收尾。"""

    def __init__(
        self,
        expander: MaaNikkiExpander,
        user: TaskUserItem,
        config: UserEntry | None,
        *,
        device: DeviceHandle | None = None,
        session_factory: SessionFactory | None = None,
        history_writer: _HistoryWriter | None = None,
        notifier: _Notifier | None = None,
        now_fn: NowFn | None = None,
        temp_root: Path | None = None,
    ) -> None:
        """显式初始化会话状态与依赖引用，避免动态属性。"""
        super().__init__(expander, user, config, device=device)
        self._maa_expander = expander
        self._session_factory: SessionFactory = (
            session_factory or _default_session_factory
        )
        self._history_writer: _HistoryWriter | None = history_writer
        self._notifier: _Notifier | None = notifier
        self._now_fn: NowFn = now_fn or _default_now
        self._temp_root: Path | None = temp_root
        self._active_session: _SessionRunner | None = None
        self._current_phase: LogRecord | None = None
        self._current_report_path: Path | None = None
        self._run_dirs: list[Path] = []
        self._started_at: datetime | None = None
        self._final_status: str = "异常"
        self._final_summary: str = ""
        self._final_details: tuple[str, ...] = ()
        self._collected_lines: list[str] = []
        self._settled: bool = False

    async def check(self) -> str | None:
        """核对账号配置存在且已绑定实例名称。"""
        if not isinstance(self.user_config, MaaNikkiUserConfig):
            return "账号配置类型不是 MaaNikkiUserConfig"
        if not self.user_config.info.instance_name.strip():
            return "未选择 MaaNikki 实例名称，请先在账号配置中绑定实例"
        if self._maa_expander.exe_path is None:
            return "MaaNikki 安装路径尚未校验"
        return None

    async def main_logic(self) -> None:
        """按重试矩阵驱动 MaaNikki 运行会话并完成结果结算。"""
        assert isinstance(self.user_config, MaaNikkiUserConfig)
        exe_path = self._maa_expander.exe_path
        assert exe_path is not None
        script_info = self._maa_expander.script_config.info
        instance_name = self.user_config.info.instance_name.strip()
        self._started_at = self._now_fn()

        retries_remaining = script_info.run_times_limit
        restarts_used = 0
        partial_retries_used = 0
        last_failed_signature: str | None = None
        attempt = 0

        while True:
            attempt += 1
            attempt_started = self._now_fn()
            phase_label = f"第 {attempt} 次运行"
            phase_record = await _append_phase_log(
                self.user_info,
                phase=phase_label,
                status="运行中",
                lines=[f"开始执行 MaaNikki 实例「{instance_name}」\n"],
                started_at=attempt_started,
            )
            self._current_phase = phase_record
            run_dir = self._create_run_dir()
            report_path = run_dir / "report.json"
            self._current_report_path = report_path
            session_cfg = SessionConfig(
                exe_path=exe_path,
                instance_name=instance_name,
                control_path=run_dir / "control.json",
                report_path=report_path,
                elevated=script_info.if_elevated,
                kill_on_cancel=script_info.if_kill_on_cancel,
                poll_interval_seconds=script_info.poll_interval_seconds,
                startup_control_timeout_seconds=script_info.startup_control_timeout_seconds,
                run_timeout_seconds=script_info.run_timeout_minutes * 60.0,
                stall_timeout_seconds=script_info.stall_timeout_minutes * 60.0,
                graceful_stop_timeout_seconds=script_info.graceful_stop_timeout_seconds,
            )

            async def _on_logs(entries: tuple[RuntimeLogEntry, ...]) -> None:
                lines = [_format_log_entry(entry) for entry in entries]
                self._collected_lines.extend(lines)
                await phase_record.append_content(*lines)

            session = self._session_factory(session_cfg, _on_logs)
            self._active_session = session
            try:
                result = await session.run()
            finally:
                self._active_session = None
                try:
                    await session.close()
                except Exception as exc:
                    logger.warning(f"关闭 MaaNikki 会话失败: {exc}")

            if result.report is not None:
                report_lines = [f"{line}\n" for line in result.report.to_log_lines()]
                self._collected_lines.extend(report_lines)
                await phase_record.append_content(*report_lines)
            elif result.failure_reason:
                line = f"{result.failure_reason}\n"
                self._collected_lines.append(line)
                await phase_record.append_content(line)

            decision, last_failed_signature = _evaluate_attempt(
                result,
                partial_policy=script_info.partial_failure_policy,
                restarts_used=restarts_used,
                partial_retries_used=partial_retries_used,
                retries_remaining=retries_remaining,
                last_failed_signature=last_failed_signature,
            )
            await phase_record.set_state(status=decision.summary)

            if decision.counts_as_restart:
                restarts_used += 1
            if decision.counts_as_partial_retry:
                partial_retries_used += 1
            if decision.consume_budget:
                retries_remaining = max(0, retries_remaining - 1)

            if not decision.should_retry:
                self._final_status = decision.final_status or "异常"
                self._final_summary = decision.summary
                self._final_details = (
                    result.report.to_notification_details()
                    if result.report is not None
                    else ()
                )
                break

            logger.info(f"准备重试 MaaNikki 实例「{instance_name}」: {decision.summary}")

        await self._commit_user_result()
        await self._write_history()
        await self._push_user_notification()
        self._settled = True

    async def finish(self) -> None:
        """在取消保护窗口内收尾活跃会话、补全取消/异常结算并清理临时契约目录。"""
        session = self._active_session
        self._active_session = None
        if session is not None:
            try:
                await session.stop(reason="任务收尾")
            except Exception as exc:
                logger.warning(f"收尾停止 MaaNikki 会话失败: {exc}")
            try:
                await session.close()
            except Exception as exc:
                logger.warning(f"收尾关闭 MaaNikki 会话失败: {exc}")

        if not self._settled:
            await self._settle_interrupted_run()

        for run_dir in self._run_dirs:
            try:
                shutil.rmtree(run_dir, ignore_errors=False)
            except FileNotFoundError:
                continue
            except OSError as exc:
                logger.warning(f"清理运行临时目录失败 {run_dir}: {exc}")
        self._run_dirs.clear()

    async def _settle_interrupted_run(self) -> None:
        cancelled = bool(self.cancelled) or self.task_info.info.status == "cancelled"
        if not cancelled and self.error is None:
            return
        if cancelled:
            summary, details = await self._read_cancelled_report()
            self._final_status = "已取消"
            self._final_summary = summary
            self._final_details = details
        else:
            self._final_status = "异常"
            self._final_summary = str(self.error)
            self._final_details = ()

        if self._current_phase is not None:
            try:
                await self._current_phase.set_state(status=self._final_summary)
            except Exception as exc:
                logger.warning(f"更新中断阶段日志状态失败: {exc}")
        if isinstance(self.user_config, MaaNikkiUserConfig):
            self.user_config.info.proxy_status = self._final_status
            self.user_config.info.last_result = self._final_summary
            try:
                await self.user_config.commit()
            except Exception as exc:
                logger.warning(f"提交中断账号状态失败: {exc}")
        if self._final_details:
            self.user_info.set_completion_details(self._final_details)
        self._maa_expander.record_user_summary(
            self.user_info.uid,
            summary=self._final_summary,
            details=self._final_details,
        )
        await self._write_history()
        await self._push_user_notification()
        self._settled = True

    async def _read_cancelled_report(self) -> tuple[str, tuple[str, ...]]:
        report_path = self._current_report_path
        if report_path is None or not report_path.is_file():
            return _MANUAL_CANCEL_SUMMARY, ()
        try:
            report = RunReport.from_file(report_path)
        except ContractError as exc:
            logger.warning(f"取消后读取 MaaNikki 运行报告失败: {exc}")
            return _MANUAL_CANCEL_SUMMARY, ()
        lines = [f"{line}\n" for line in report.to_log_lines()]
        self._collected_lines.extend(lines)
        if self._current_phase is not None:
            try:
                await self._current_phase.append_content(*lines)
            except Exception as exc:
                logger.warning(f"追加取消报告日志失败: {exc}")
        return _normalize_cancel_summary(report.message), report.to_notification_details()

    def _create_run_dir(self) -> Path:
        base = self._temp_root or Path(tempfile.gettempdir())
        run_dir = base / f"maanikki-run-{uuid4().hex[:12]}"
        run_dir.mkdir(parents=True, exist_ok=False)
        self._run_dirs.append(run_dir)
        return run_dir

    async def _commit_user_result(self) -> None:
        assert isinstance(self.user_config, MaaNikkiUserConfig)
        self.user_config.info.proxy_status = self._final_status
        self.user_config.info.last_result = self._final_summary
        await self.user_config.commit()
        if self._final_details:
            self.user_info.set_completion_details(self._final_details)
        await self.user_info.set_state(status=self._final_status)
        self._maa_expander.record_user_summary(
            self.user_info.uid,
            summary=self._final_summary,
            details=self._final_details,
        )

    async def _push_user_notification(self) -> None:
        if not isinstance(self.user_config, MaaNikkiUserConfig):
            return
        if not self.user_config.notify.enabled:
            return
        finished_at = self._now_fn()
        started_at = self._started_at or finished_at
        user_name = self.user_info.info.name or str(self.user_info.uid)
        result_line = (
            f"{self._final_status} - {self._final_summary}"
            if self._final_summary
            else self._final_status
        )
        body_lines = [
            f"账号: {user_name}",
            f"开始时间: {started_at:%Y-%m-%d %H:%M:%S}",
            f"结束时间: {finished_at:%Y-%m-%d %H:%M:%S}",
            f"执行结果: {result_line}",
            *self._final_details,
        ]
        payload = NotifyPayload(
            title=f"{finished_at:%m-%d} | {user_name}的 MaaNikki 运行结果",
            text="\n".join(body_lines),
        )
        notifier = self._notifier or Notify
        try:
            target = notifier.user_target(self.user_config)
            await notifier.dispatch_task_notification(
                payload,
                [target],
                task_info=self.task_info,
            )
        except Exception as exc:
            logger.warning(f"推送账号级 MaaNikki 通知失败: {exc}")

    async def _write_history(self) -> None:
        history_status: HistoryStatus = (
            "success"
            if self._final_status == "完成"
            else "cancelled"
            if self._final_status == "已取消"
            else "error"
        )
        writer = self._history_writer or History
        record = HistoryWrite(
            time=self._now_fn(),
            username=self.user_info.info.name,
            script_name=self.script_info.info.name,
            status=history_status,
            message=self._final_summary,
            logs="".join(self._collected_lines),
            data={},
        )
        try:
            await writer.record(record)
        except Exception as exc:
            logger.warning(f"写入 MaaNikki 历史记录失败: {exc}")


class _GuiModeWorker(ModeWorker):
    """共享的 MaaNikki 桌面端配置与只读查看执行器实现。"""

    _mode_label: str = "桌面模式"

    def __init__(
        self,
        expander: MaaNikkiExpander,
        user: TaskUserItem,
        config: UserEntry | None,
        *,
        device: DeviceHandle | None = None,
        gui_launcher: GuiLauncher | None = None,
        now_fn: NowFn | None = None,
        sleep: SleepFn | None = None,
        process_manager_factory: ProcessManagerFactory | None = None,
    ) -> None:
        super().__init__(expander, user, config, device=device)
        self._maa_expander = expander
        self._gui_launcher: GuiLauncher = gui_launcher or launch_gui
        self._now_fn: NowFn = now_fn or _default_now
        self._sleep: SleepFn = sleep or asyncio.sleep
        self._process_factory: ProcessManagerFactory | None = process_manager_factory
        self._manager: ProcessManager | None = None

    async def main_logic(self) -> None:
        """启动 MaaNikki 桌面端并等待用户关闭或任务取消。"""
        exe_path = self._maa_expander.exe_path
        if exe_path is None:
            raise SessionError("MaaNikki 安装路径尚未校验")
        phase_record = await _append_phase_log(
            self.user_info,
            phase=self._mode_label,
            status="运行中",
            lines=[f"已启动 MaaNikki {self._mode_label}: {exe_path}\n"],
            started_at=self._now_fn(),
        )
        self._manager = await self._gui_launcher(
            exe_path=exe_path,
            elevated=self._maa_expander.script_config.info.if_elevated,
            process_manager_factory=self._process_factory,
        )
        while await self._manager.is_running():
            if self.task_info.info.status == "cancelled":
                raise asyncio.CancelledError
            await self._sleep(1.0)
        action = getattr(self.task_info, "native_config_action", None)
        summary = (
            f"{self._mode_label}已结束（动作：{action}）"
            if action
            else f"{self._mode_label}已结束"
        )
        await phase_record.set_state(status=summary)
        await self.user_info.set_state(status="完成")

    async def finish(self) -> None:
        """在取消保护窗口内释放桌面端进程跟踪。"""
        manager = self._manager
        self._manager = None
        if manager is None:
            return
        try:
            if await manager.is_running():
                await manager.kill()
            else:
                await manager.clear()
        except Exception as exc:
            logger.warning(f"清理 MaaNikki {self._mode_label}进程失败: {exc}")


class MaaNikkiScriptConfigWorker(_GuiModeWorker, ScriptConfigWorker):
    """L4：打开 MaaNikki 原生界面供用户编辑配置。"""

    _mode_label = "配置编辑"


class MaaNikkiScriptViewWorker(_GuiModeWorker, ScriptViewWorker):
    """L4：以只读查看模式启动 MaaNikki 桌面端。"""

    _mode_label = "配置查看"
