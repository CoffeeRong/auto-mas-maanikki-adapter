"""L3：MaaNikki 重试判定、结构化通知组装与历史记录归档辅助模块。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from html import escape
from typing import Literal
from uuid import UUID

from auto_mas_core import Plugin, TaskUserItem
from auto_mas_core.execution_session import is_worker
from auto_mas_core.host.models_schema import (
    HistoryAttachmentInput,
    HistoryStatus,
    HistoryWrite,
)
from auto_mas_core.log_flow import Node, NodeDisplayStatus
from auto_mas_core.notify import (
    NotificationImage,
    NotifyPayload,
    TaskResultReport,
    image_reference,
)
from auto_mas_core.utils import get_logger

from .contract import (
    HIGHLIGHT_LABELS,
    LOGGER_NAME,
    MAX_NOTIFICATION_IMAGES,
    InstanceRuntimeState,
    PartialFailurePolicy,
    RunOutcome,
    RunReport,
    RuntimeLogEntry,
    format_duration_cn,
)
from .session import HookRunResult, SessionResult

logger = get_logger(LOGGER_NAME)
MANUAL_CANCEL_SUMMARY = "任务已被用户手动中止"
ScreenshotItem = tuple[str, NotificationImage]
ReplaySaver = Callable[[], Awaitable[object]]
CloseReason = Literal["complete", "timeout", "worker_error", "capacity"]

_TASK_STATUS_TO_NODE_STATUS: dict[str, NodeDisplayStatus] = {
    "succeeded": "success",
    "completed": "success",
    "success": "success",
    "running": "running",
    "failed": "failed",
    "error": "failed",
    "skipped": "skipped",
    "cancelled": "warning",
    "canceled": "warning",
}


@dataclass(frozen=True)
class AttemptDecision:
    """单次 MaaNikki 运行尝试的重试与终态裁决。"""

    should_retry: bool
    consume_budget: bool
    final_status: str | None
    summary: str
    counts_as_restart: bool = False
    counts_as_partial_retry: bool = False


def normalize_cancel_summary(message: str) -> str:
    """将停机协议原文归一为友好提示，同时保留具体业务原因。"""
    cleaned = message.strip()
    lowered = cleaned.lower()
    if not cleaned or "stop-and-quit" in lowered or "stop_and_quit" in lowered:
        return MANUAL_CANCEL_SUMMARY
    return cleaned


def format_log_entry(entry: RuntimeLogEntry) -> str:
    """格式化单条实时日志供阶段日志追加。"""
    prefix = f"[{entry.timestamp}] " if entry.timestamp else ""
    level = f"[{entry.level.upper()}] " if entry.level else ""
    return f"{prefix}{level}{entry.message}\n"


def format_hook_output_lines(result: HookRunResult) -> list[str]:
    """格式化前置/后置钩子脚本输出为阶段日志行列表。"""
    lines: list[str] = []
    if result.stdout.strip():
        lines.extend(f"{line}\n" for line in result.stdout.splitlines())
    if result.stderr.strip():
        lines.extend(f"[stderr] {line}\n" for line in result.stderr.splitlines())
    lines.append(f"{result.message}\n")
    return lines


def evaluate_attempt(
    result: SessionResult,
    *,
    partial_policy: PartialFailurePolicy,
    restarts_used: int,
    partial_retries_used: int,
    retries_remaining: int,
    last_failed_signature: str | None,
) -> tuple[AttemptDecision, str | None]:
    """按冻结重试矩阵决定继续重试还是结束当前账号。"""
    if result.failure_kind == "cancelled":
        return (
            AttemptDecision(
                should_retry=False,
                consume_budget=False,
                final_status="已取消",
                summary=normalize_cancel_summary(result.failure_reason or ""),
            ),
            last_failed_signature,
        )

    report = result.report
    if report is None:
        can_retry = retries_remaining > 0 and result.failure_kind != "corrupt_report"
        return (
            AttemptDecision(
                should_retry=can_retry,
                consume_budget=True,
                final_status=None if can_retry else "异常",
                summary=result.failure_reason or "MaaNikki 未返回有效运行报告",
            ),
            last_failed_signature,
        )

    if report.outcome is RunOutcome.CANCELLED:
        return (
            AttemptDecision(
                should_retry=False,
                consume_budget=False,
                final_status="已取消",
                summary=normalize_cancel_summary(report.message),
            ),
            last_failed_signature,
        )

    if report.outcome is RunOutcome.SUCCEEDED:
        note = report.message or "任务执行完成"
        if report.has_giant_meteor:
            note = f"{note}（{HIGHLIGHT_LABELS['giant_meteor_found']}）"
        return (
            AttemptDecision(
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
                AttemptDecision(
                    should_retry=True,
                    consume_budget=False,
                    final_status=None,
                    summary="客户端要求重启更新，不扣除重试次数自动重拉 1 次",
                    counts_as_restart=True,
                ),
                last_failed_signature,
            )
        return (
            AttemptDecision(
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
                AttemptDecision(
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
                AttemptDecision(
                    should_retry=True,
                    consume_budget=True,
                    final_status=None,
                    summary=f"部分任务未完成，执行一次补跑重试：{report.message}",
                    counts_as_partial_retry=True,
                ),
                last_failed_signature,
            )
        return (
            AttemptDecision(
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
            AttemptDecision(
                should_retry=False,
                consume_budget=False,
                final_status="异常",
                summary=f"相同失败原因重复出现，直接收口：{report.message}",
            ),
            signature,
        )
    can_retry = retries_remaining > 0
    return (
        AttemptDecision(
            should_retry=can_retry,
            consume_budget=True,
            final_status=None if can_retry else "异常",
            summary=report.message or "MaaNikki 执行失败",
        ),
        signature,
    )


def build_user_notification_html(
    body_lines: Sequence[str],
    *,
    screenshots: Sequence[ScreenshotItem],
) -> str | None:
    """按需构造带内联诊断截图引用的 HTML 通知正文。"""
    if not screenshots:
        return None
    body_html = "".join(f"<p>{escape(line)}</p>" for line in body_lines)
    shots_html = "".join(
        f"<p>{escape(label)}</p>"
        f'<img src="{image_reference(image.id)}" alt="{escape(label)}" '
        f'style="max-width: 100%; border: 1px solid #ddd; border-radius: 8px;">'
        for label, image in screenshots
    )
    return f"{body_html}<p><strong>失败诊断截图</strong></p>{shots_html}"


def should_push_user_notification(
    *,
    notify_enabled: bool,
    only_on_failure: bool,
    notify_on_giant_meteor: bool,
    final_status: str,
    report: RunReport | None,
) -> bool:
    """按账号级降噪开关与巨型陨星高亮规则判定是否发送账号通知。"""
    if not notify_enabled:
        return False
    if not only_on_failure:
        return True
    if final_status != "完成":
        return True
    if report is not None and report.outcome in (RunOutcome.FAILED, RunOutcome.PARTIAL):
        return True
    return bool(
        notify_on_giant_meteor and report is not None and report.has_giant_meteor
    )


def build_user_notification_payload(
    *,
    user_name: str,
    started_at: datetime,
    finished_at: datetime,
    final_status: str,
    final_summary: str,
    details: Sequence[str],
    screenshots: Sequence[ScreenshotItem],
    giant_meteor_found: bool = False,
) -> NotifyPayload:
    """构造账号级独立通知载体。"""
    result_line = (
        f"{final_status} - {final_summary}" if final_summary else final_status
    )
    body_lines = [
        f"账号: {user_name}",
        f"开始时间: {started_at:%Y-%m-%d %H:%M:%S}",
        f"结束时间: {finished_at:%Y-%m-%d %H:%M:%S}",
        f"执行结果: {result_line}",
        *details,
    ]
    html_body = build_user_notification_html(body_lines, screenshots=screenshots)
    prefix = "🌟 巨型陨星提醒 | " if giant_meteor_found else ""
    return NotifyPayload(
        title=f"{prefix}{finished_at:%m-%d} | {user_name}的 MaaNikki 运行结果",
        text="\n".join(body_lines),
        html=html_body,
        images=tuple(img for _, img in screenshots),
    )


def collect_report_screenshots(
    users: Sequence[TaskUserItem],
    *,
    user_screenshots: Mapping[UUID, tuple[ScreenshotItem, ...]],
    limit: int = MAX_NOTIFICATION_IMAGES,
) -> tuple[ScreenshotItem, ...]:
    """跨账号去重汇集托管级报告所需的失败诊断截图。"""
    collected: list[ScreenshotItem] = []
    seen_ids: set[str] = set()
    for user in users:
        user_name = user.info.name or str(user.uid)
        for label, image in user_screenshots.get(user.uid, ()):
            if image.id in seen_ids:
                continue
            seen_ids.add(image.id)
            collected.append((f"{user_name} · {label}", image))
            if len(collected) >= limit:
                return tuple(collected)
    return tuple(collected)


def _aggregate_script_report_lines(
    reports: Sequence[RunReport],
    *,
    update_summary: str = "",
) -> tuple[str, ...]:
    """跨账号汇总公开 ``RunReport`` 关键指标用于托管日报卡片顶部。"""
    header: list[str] = []
    if update_summary.strip():
        header.append(f"🔄 更新状态：{update_summary.strip()}")
    if not reports:
        return tuple(header)

    energy_spent = 0
    bling_gained = 0
    starlight_gained = 0
    particles_gained = 0
    realm_runs = 0
    combat_runs = 0
    open_world_pickups = 0
    total_duration = 0.0
    has_duration = False
    has_metrics = False
    meteor_count = 0

    for report in reports:
        if report.has_giant_meteor:
            meteor_count += 1
        if report.duration_secs is not None:
            has_duration = True
            total_duration += report.duration_secs
        metrics = report.metrics
        if metrics is not None:
            has_metrics = True
            energy_spent += metrics.energy_spent
            bling_gained += metrics.bling_gained
            starlight_gained += metrics.starlight_crystals_gained
            particles_gained += metrics.particles_gained
            realm_runs += metrics.realm_runs
            combat_runs += metrics.combat_runs
            open_world_pickups += metrics.open_world_pickups

    parts: list[str] = []
    if has_metrics:
        if energy_spent > 0:
            parts.append(f"耗体 {energy_spent:,}")
        if realm_runs > 0:
            parts.append(f"幻境 {realm_runs} 次")
        if combat_runs > 0:
            parts.append(f"战斗 {combat_runs} 次")
        if bling_gained > 0:
            parts.append(f"噗灵 +{bling_gained:,}")
        if starlight_gained > 0:
            parts.append(f"星光结晶 +{starlight_gained:,}")
        if particles_gained > 0:
            parts.append(f"闪光粒子 +{particles_gained:,}")
        if open_world_pickups > 0:
            parts.append(f"采集 +{open_world_pickups:,}")
    if meteor_count > 0:
        parts.append(f"巨型陨星 {meteor_count} 次")
    if has_duration:
        parts.append(f"总耗时 {format_duration_cn(total_duration)}")
    if parts:
        header.append(f"📊 本轮汇总：{' · '.join(parts)}")
    return tuple(header)


def build_proxy_result_report(
    *,
    script_name: str,
    started_at: datetime,
    finished_at: datetime,
    users: Sequence[TaskUserItem],
    cancelled: bool,
    user_summaries: Mapping[UUID, str],
    user_details: Mapping[UUID, tuple[str, ...]],
    user_screenshots: Mapping[UUID, tuple[ScreenshotItem, ...]],
    user_reports: Mapping[UUID, RunReport] | None = None,
    update_summary: str = "",
) -> tuple[str, str, TaskResultReport, tuple[NotificationImage, ...]]:
    """汇总托管级代理报告文本、标题、报告对象与附带图片元组。"""
    completed = 0
    skipped = 0
    rows: list[str] = []
    reports_for_header: list[RunReport] = []
    for user in users:
        status = user.info.status
        if cancelled and status in ("等待", "运行"):
            status = "已取消"
        if status == "完成":
            completed += 1
        elif status == "跳过":
            skipped += 1
        name = user.info.name or str(user.uid)
        summary = user_summaries.get(user.uid)
        if not summary and status == "已取消":
            summary = MANUAL_CANCEL_SUMMARY
        rows.append(
            f"{name}：{status} - {summary}" if summary else f"{name}：{status}"
        )
        details = user_details.get(user.uid, ())
        if details:
            user.set_completion_details(details)
            rows.extend(details)
        if user_reports is not None and user.uid in user_reports:
            reports_for_header.append(user_reports[user.uid])

    header_lines = _aggregate_script_report_lines(
        reports_for_header, update_summary=update_summary
    )
    if header_lines:
        rows = [*header_lines, *rows]

    uncompleted = len(users) - completed - skipped
    result_text = "\n".join(rows)
    report_shots = collect_report_screenshots(
        users, user_screenshots=user_screenshots
    )
    report_payload: dict[str, object] = {
        "title": "自动代理任务报告",
        "script_name": script_name,
        "start_time": started_at.strftime("%Y-%m-%d %H:%M:%S"),
        "end_time": finished_at.strftime("%Y-%m-%d %H:%M:%S"),
        "completed_count": completed,
        "uncompleted_count": uncompleted,
        "result": result_text,
    }
    if header_lines:
        report_payload["summary_title"] = " · ".join(header_lines)
    if report_shots:
        report_payload["screenshots"] = [
            {"image_ref": image_reference(img.id), "label": label}
            for label, img in report_shots
        ]
    title = f"{finished_at:%m-%d} | {script_name}的自动代理任务报告"
    report = TaskResultReport.from_message(report_payload)  # type: ignore[arg-type]
    images = tuple(img for _, img in report_shots)
    return title, result_text, report, images


def build_history_data(
    *,
    instance_name: str,
    final_status: str,
    report: RunReport | None,
    started_at: datetime,
    finished_at: datetime,
    attempts: int,
    screenshots_count: int,
) -> dict[str, dict[str, object]]:
    """构造符合宿主 ``HistoryStatistic`` 契约的结构化运行统计字典。"""
    duration = round(max(0.0, (finished_at - started_at).total_seconds()), 2)
    giant_meteor = bool(report is not None and report.has_giant_meteor)
    failed_tasks = [
        {"label": item.label, "detail": item.detail}
        for item in (report.failed_tasks if report is not None else ())
    ]
    data: dict[str, dict[str, object]] = {
        "maanikki_run": {
            "kind": "keyed_snapshot",
            "value": {
                "instance_name": instance_name,
                "status": final_status,
                "outcome": report.outcome.value if report is not None else "unknown",
                "exit_code": report.exit_code if report is not None else -1,
                "attempts": attempts,
                "duration_seconds": duration,
                "giant_meteor_found": giant_meteor,
                "highlights": list(report.highlights) if report is not None else [],
                "summary_lines": (
                    list(report.summary_lines) if report is not None else []
                ),
                "failed_tasks": failed_tasks,
                "diagnostics_dir": (
                    report.diagnostics_dir
                    if report is not None and report.diagnostics_dir
                    else ""
                ),
                "screenshots_count": screenshots_count,
                "schema_version": report.schema_version if report is not None else 0,
            },
        },
        "attempts": {"kind": "counter", "value": attempts},
        "giant_meteor_found": {"kind": "counter", "value": 1 if giant_meteor else 0},
        "failed_tasks_count": {"kind": "counter", "value": len(failed_tasks)},
    }
    if report is not None:
        data.update(report.to_history_data())
    return data


def build_log_analysis_nodes(
    state: InstanceRuntimeState,
    *,
    timestamp: float | None = None,
) -> tuple[Node, ...]:
    """将 ``GET /api/maa/state`` 快照映射为宿主实时 ``LogAnalysis`` 节点树。"""
    nodes: list[Node] = []
    for item in state.task_items:
        node_status: NodeDisplayStatus = _TASK_STATUS_TO_NODE_STATUS.get(
            item.status.lower(), "info"
        )
        nodes.append(
            Node(
                sequence=item.order,
                node_type="task",
                text=item.task_id,
                source="push",
                timestamp=timestamp,
                node_id=f"maanikki/{item.task_id}",
                status=node_status,
            )
        )
    if nodes:
        return tuple(nodes)
    overall = (state.overall_status or "").strip()
    if overall:
        status: NodeDisplayStatus = _TASK_STATUS_TO_NODE_STATUS.get(
            overall.lower(), "running" if state.is_running else "info"
        )
        label = f"实例状态：{overall}"
    elif state.is_running:
        status = "running"
        label = "MaaNikki 正在执行任务"
    elif state.connected:
        status = "info"
        label = "已连接控制器，等待任务调度"
    else:
        status = "info"
        label = "正在初始化 MaaNikki 会话"
    return (
        Node(
            sequence=1,
            node_type="status",
            text=label,
            source="push",
            timestamp=timestamp,
            node_id="maanikki/runtime-status",
            status=status,
        ),
    )


def build_terminal_log_analysis_nodes(
    *,
    report: RunReport | None,
    final_status: str,
    final_summary: str,
    last_nodes: tuple[Node, ...] = (),
    timestamp: float | None = None,
) -> tuple[Node, ...]:
    """在账号终态结算时生成完整的最终 ``LogAnalysis`` 节点列表。"""
    if report is None:
        if last_nodes:
            return last_nodes
        status: NodeDisplayStatus = (
            "success"
            if final_status == "完成"
            else "warning"
            if final_status == "已取消"
            else "failed"
        )
        return (
            Node(
                sequence=1,
                node_type="summary",
                text=final_summary or final_status,
                source="push",
                timestamp=timestamp,
                node_id="maanikki/final-summary",
                status=status,
            ),
        )

    nodes: list[Node] = list(last_nodes)
    seq = len(nodes)
    for idx, line in enumerate(report.summary_lines, start=1):
        cleaned = line.strip()
        if not cleaned:
            continue
        seq += 1
        nodes.append(
            Node(
                sequence=seq,
                node_type="summary",
                text=cleaned,
                source="push",
                timestamp=timestamp,
                node_id=f"maanikki/summary-{idx}",
                status="success" if report.outcome is RunOutcome.SUCCEEDED else "info",
            )
        )
    for item in report.highlights:
        seq += 1
        nodes.append(
            Node(
                sequence=seq,
                node_type="highlight",
                text=HIGHLIGHT_LABELS.get(item, item),
                source="push",
                timestamp=timestamp,
                node_id=f"maanikki/highlight-{item}",
                status="success",
            )
        )
    for idx, task in enumerate(report.failed_tasks, start=1):
        seq += 1
        detail = f"（{task.detail}）" if task.detail.strip() else ""
        nodes.append(
            Node(
                sequence=seq,
                node_type="failed_task",
                text=f"{task.label}{detail}",
                source="push",
                timestamp=timestamp,
                node_id=f"maanikki/failed-{idx}",
                status="failed",
            )
        )
    if not nodes:
        seq += 1
        nodes.append(
            Node(
                sequence=seq,
                node_type="summary",
                text=final_summary or report.message or final_status,
                source="push",
                timestamp=timestamp,
                node_id="maanikki/final-summary",
                status=(
                    "success"
                    if final_status == "完成"
                    else "warning"
                    if final_status == "已取消"
                    else "failed"
                ),
            )
        )
    return tuple(nodes)


async def attach_failure_replay(
    record: HistoryWrite,
    *,
    replay_saver: ReplaySaver | None = None,
) -> None:
    """在失败且非子会话 worker 时调用 OBS 回放服务并将视频附带进历史记录。"""
    if record.status != "error":
        return
    if replay_saver is None and is_worker():
        return
    try:
        save = replay_saver or Plugin.services.get("obs.save_replay")
        if save is None:
            return
        replay = await save()
        if replay is None:
            return
        path = getattr(replay, "path", None)
        archive_mode = getattr(replay, "archive_mode", "move")
        if path is None:
            return
        record.attachments.append(
            HistoryAttachmentInput(
                path=path,
                archive_mode=archive_mode,
                kind="video",
                role="failure_replay",
                display_name="失败回放",
            )
        )
    except Exception as exc:
        logger.warning(f"保存 OBS 失败回放不可用，继续保存历史记录: {exc}")


def build_history_record(
    *,
    finished_at: datetime,
    username: str,
    script_name: str,
    final_status: str,
    final_summary: str,
    logs: str,
    data: dict[str, dict[str, object]] | None = None,
) -> HistoryWrite:
    """构造单次账号执行的标准历史归档条目。"""
    history_status: HistoryStatus = (
        "success"
        if final_status == "完成"
        else "cancelled"
        if final_status == "已取消"
        else "error"
    )
    return HistoryWrite(
        time=finished_at,
        username=username,
        script_name=script_name,
        status=history_status,
        message=final_summary,
        logs=logs,
        data=dict(data) if data else {},  # type: ignore[arg-type]
    )
