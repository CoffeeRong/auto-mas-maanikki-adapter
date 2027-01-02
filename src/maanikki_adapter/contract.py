"""L0：MaaNikki 公开自动化契约常量、冻结数据模型与严格解析校验（零内部依赖）。"""

from __future__ import annotations

import json
import math
import re
import string
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from enum import StrEnum
from pathlib import Path
from typing import Literal, cast
from urllib.parse import urlsplit

PLUGIN_ID = "maanikki_adapter"
SCRIPT_TYPE_KEY = "MaaNikki"
SCHEMA_VERSION = 1
RUN_REPORT_V2_SCHEMA_VERSION = 2
SUPPORTED_RUN_REPORT_VERSIONS = frozenset({SCHEMA_VERSION, RUN_REPORT_V2_SCHEMA_VERSION})
UPDATE_SCHEMA_VERSION = 1
DEFAULT_EXE_NAME = "MaaNikki.exe"
LOGGER_NAME = "MaaNikki 自动代理"
UNSET_VALUE = "-"
HIGHLIGHT_GIANT_METEOR = "giant_meteor_found"
GAME_DAY_TZ = timezone(timedelta(hours=4))
MAX_NOTIFICATION_IMAGES = 4
MAX_NOTIFICATION_IMAGE_BYTES = 2 * 1024 * 1024
NOTIFICATION_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
IMAGE_MIME_BY_SUFFIX: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
_ALLOWED_PROXY_SCHEMES = frozenset({"http", "https", "socks5", "socks5h"})

_UNSUPPORTED_CLI_PATTERNS = (
    "unrecognized arguments",
    "unrecognized option",
    "unknown option",
    "unknown flag",
    "unknown argument",
    "no such option",
    "unexpected argument",
    "invalid option",
    "unsupported option",
    "unsupported flag",
    "不支持的参数",
    "未知参数",
    "无法识别的参数",
    "未识别的选项",
)
_IMAGE_ID_INVALID_RE = re.compile(r"[^A-Za-z0-9_.-]+")

CONTROL_HEADER_STOP_TOKEN = "X-Stop-Token"
STOP_AND_QUIT_PATH = "/api/system/stop-and-quit"
STATE_PATH = "/api/maa/state"
LOGS_PATH = "/api/logs"

_HEX_DIGITS = frozenset(string.hexdigits)
_STOP_TOKEN_LENGTH = 64
_MAX_PORT = 65535
_LOOPBACK_HOST = "127.0.0.1"


class RunOutcome(StrEnum):
    """MaaNikki ``--autostart`` 冻结退出结果。"""

    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"
    RESTART_REQUIRED = "restart_required"
    CANCELLED = "cancelled"


class PartialFailurePolicy(StrEnum):
    """退出码 ``2``（部分失败）的处理策略。"""

    WARN_AND_PASS = "warn_and_pass"
    FAIL = "fail"
    RETRY_ONCE = "retry_once"


class RunTaskStatus(StrEnum):
    """``RunReport v2`` 单个子任务终态。"""

    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


class UpdateMode(StrEnum):
    """托管级 MaaNikki 自动更新策略。"""

    OFF = "off"
    CHECK_ONLY = "check_only"
    AUTO_APPLY = "auto_apply"


class UpdateSource(StrEnum):
    """MaaNikki 无头更新检查/下载来源。"""

    AUTO = "auto"
    GITHUB = "github"
    MIRRORCHYAN = "mirrorchyan"


class UpdateChannel(StrEnum):
    """MaaNikki 更新频道。"""

    STABLE = "stable"
    BETA = "beta"


class UpdateCheckStatus(StrEnum):
    """``--check-update`` 输出状态。"""

    UP_TO_DATE = "up_to_date"
    UPDATE_AVAILABLE = "update_available"


class UpdateApplyStatus(StrEnum):
    """``--apply-update`` 输出状态。"""

    UP_TO_DATE = "up_to_date"
    UPDATED = "updated"
    FAILED = "failed"


OUTCOME_TO_EXIT_CODE: dict[RunOutcome, int] = {
    RunOutcome.SUCCEEDED: 0,
    RunOutcome.PARTIAL: 2,
    RunOutcome.FAILED: 1,
    RunOutcome.RESTART_REQUIRED: 10,
    RunOutcome.CANCELLED: 130,
}

EXIT_CODE_TO_OUTCOME: dict[int, RunOutcome] = {
    code: outcome for outcome, code in OUTCOME_TO_EXIT_CODE.items()
}

HIGHLIGHT_LABELS: dict[str, str] = {
    HIGHLIGHT_GIANT_METEOR: "发现巨型陨星",
}

HistoryStatusValue = Literal["success", "error", "skipped", "cancelled"]


class ContractError(ValueError):
    """上游契约文件或 HTTP 载荷缺失、损坏或不符合冻结 schema。"""


def _reject_non_json_constant(token: str) -> None:
    raise ContractError(f"JSON 含非法数值常量: {token}")


def _parse_finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ContractError(f"JSON 数值超出有限范围: {token}")
    return value


def parse_strict_json(raw: str | bytes, *, source: str) -> object:
    """严格解析 UTF-8 JSON，拒绝 NaN / Infinity 与损坏语法。

    Args:
        raw: JSON 文本或字节流。
        source: 报错定位用来源说明。

    Returns:
        解析后的 JSON 对象。

    Raises:
        ContractError: 编码非法、语法损坏或包含非有限数值。
    """
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    except UnicodeDecodeError as exc:
        raise ContractError(f"{source} 不是有效的 UTF-8 编码: {exc}") from exc
    if not isinstance(text, str) or not text.strip():
        raise ContractError(f"{source} 内容为空")
    try:
        return json.loads(
            text,
            parse_constant=_reject_non_json_constant,
            parse_float=_parse_finite_float,
        )
    except json.JSONDecodeError as exc:
        raise ContractError(f"{source} JSON 损坏: {exc}") from exc


def _require_mapping(value: object, *, source: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ContractError(f"{source} 必须是 JSON 对象")
    return cast(Mapping[str, object], value)


def _require_int(data: Mapping[str, object], key: str, *, source: str) -> int:
    value = data.get(key)
    if type(value) is not int:
        raise ContractError(f"{source}.{key} 必须是整数")
    return value


def _require_str(
    data: Mapping[str, object],
    key: str,
    *,
    source: str,
    allow_empty: bool = False,
) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise ContractError(f"{source}.{key} 必须是字符串")
    if not allow_empty and not value.strip():
        raise ContractError(f"{source}.{key} 不能为空")
    return value


def _require_str_tuple(
    data: Mapping[str, object],
    key: str,
    *,
    source: str,
) -> tuple[str, ...]:
    value = data.get(key)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ContractError(f"{source}.{key} 必须是字符串数组")
    return tuple(value)


def _require_schema_version(
    data: Mapping[str, object],
    *,
    source: str,
    allowed: frozenset[int] = frozenset({SCHEMA_VERSION}),
) -> int:
    version = _require_int(data, "schema_version", source=source)
    if version not in allowed:
        expected = " / ".join(str(item) for item in sorted(allowed))
        raise ContractError(
            f"{source}.schema_version 不受支持: {version}（期望 {expected}）"
        )
    return version


def _require_bool(data: Mapping[str, object], key: str, *, source: str) -> bool:
    value = data.get(key)
    if type(value) is not bool:
        raise ContractError(f"{source}.{key} 必须是布尔值")
    return value


def _require_non_negative_int(data: Mapping[str, object], key: str, *, source: str) -> int:
    value = _require_int(data, key, source=source)
    if value < 0:
        raise ContractError(f"{source}.{key} 不能为负数: {value}")
    return value


def _require_optional_non_negative_int(
    data: Mapping[str, object], key: str, *, source: str
) -> int | None:
    value = data.get(key)
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise ContractError(f"{source}.{key} 必须是非负整数或 null")
    return value


def _require_optional_str(
    data: Mapping[str, object], key: str, *, source: str
) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ContractError(f"{source}.{key} 必须是字符串或 null")
    return value.strip() or None


def _require_non_negative_float(
    data: Mapping[str, object], key: str, *, source: str
) -> float:
    value = data.get(key)
    if type(value) not in (int, float):
        raise ContractError(f"{source}.{key} 必须是非负有限数值")
    number = float(value)
    if not math.isfinite(number) or number < 0.0:
        raise ContractError(f"{source}.{key} 必须是非负有限数值: {value}")
    return number


def _require_optional_non_negative_float(
    data: Mapping[str, object], key: str, *, source: str
) -> float | None:
    if data.get(key) is None:
        return None
    return _require_non_negative_float(data, key, source=source)


def _require_aware_datetime(
    data: Mapping[str, object], key: str, *, source: str
) -> datetime:
    text = _require_str(data, key, source=source)
    normalized = f"{text[:-1]}+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ContractError(f"{source}.{key} 不是有效的 ISO-8601 时间: {text}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ContractError(f"{source}.{key} 必须包含时区偏移: {text}")
    return parsed


@dataclass(frozen=True)
class ControlInfo:
    """``--control-file`` 冻结契约（``ControlInfo v1``）。"""

    schema_version: int
    pid: int
    webserver_port: int
    stop_token: str
    instance_id: str
    instance_name: str

    @property
    def base_url(self) -> str:
        """仅绑定回环地址的本地控制服务根 URL。"""
        return f"http://{_LOOPBACK_HOST}:{self.webserver_port}"

    @property
    def stop_url(self) -> str:
        """受 ``X-Stop-Token`` 保护的优雅停机端点 URL。"""
        return f"{self.base_url}{STOP_AND_QUIT_PATH}"

    def stop_headers(self) -> dict[str, str]:
        """构造停机鉴权请求头。"""
        return {CONTROL_HEADER_STOP_TOKEN: self.stop_token}

    @classmethod
    def from_json(
        cls, raw: str | bytes, *, source: str = "<control-file>"
    ) -> ControlInfo:
        """严格解析控制信息 JSON。

        Args:
            raw: JSON 文本或字节流。
            source: 报错定位说明。

        Returns:
            通过 schema 校验的 ``ControlInfo``。
        """
        data = _require_mapping(parse_strict_json(raw, source=source), source=source)
        version = _require_schema_version(data, source=source)
        pid = _require_int(data, "pid", source=source)
        if pid <= 0:
            raise ContractError(f"{source}.pid 必须为正整数")
        port = _require_int(data, "webserver_port", source=source)
        if not 1 <= port <= _MAX_PORT:
            raise ContractError(f"{source}.webserver_port 超出端口范围: {port}")
        token = _require_str(data, "stop_token", source=source)
        if len(token) != _STOP_TOKEN_LENGTH or any(
            ch not in _HEX_DIGITS for ch in token
        ):
            raise ContractError(f"{source}.stop_token 必须是 64 位十六进制字符串")
        instance_id = _require_str(data, "instance_id", source=source)
        instance_name = _require_str(data, "instance_name", source=source)
        return cls(
            schema_version=version,
            pid=pid,
            webserver_port=port,
            stop_token=token,
            instance_id=instance_id,
            instance_name=instance_name,
        )

    @classmethod
    def from_file(cls, path: Path) -> ControlInfo:
        """从磁盘严格读取控制信息文件。"""
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise ContractError(f"读取控制文件失败 {path}: {exc}") from exc
        return cls.from_json(raw, source=str(path))


@dataclass(frozen=True)
class FailedTask:
    """运行报告中的单个失败子任务描述。"""

    label: str
    detail: str


@dataclass(frozen=True)
class RunTaskSummary:
    """``RunReport v2`` 中的单个子任务公开状态与耗时。"""

    label: str
    status: RunTaskStatus
    duration_secs: float | None = None
    detail: str | None = None


@dataclass(frozen=True)
class RunMetrics:
    """``RunReport v2`` 公开运行统计指标（不含 UID/账号键等私有信息）。"""

    is_day_summary: bool
    entry_count: int
    energy_spent: int
    energy_remaining: int | None
    zhaoxi_score: int | None
    xinghai_score: int | None
    realm_runs: int
    combat_runs: int
    bling_gained: int
    starlight_crystals_gained: int
    particles_gained: int
    realm_materials_gained: int
    combat_materials_gained: int
    open_world_pickups: int

    @classmethod
    def from_mapping(
        cls, data: Mapping[str, object], *, source: str
    ) -> RunMetrics:
        """严格校验并构造 ``RunMetrics``。"""
        return cls(
            is_day_summary=_require_bool(data, "is_day_summary", source=source),
            entry_count=_require_non_negative_int(data, "entry_count", source=source),
            energy_spent=_require_non_negative_int(data, "energy_spent", source=source),
            energy_remaining=_require_optional_non_negative_int(
                data, "energy_remaining", source=source
            ),
            zhaoxi_score=_require_optional_non_negative_int(
                data, "zhaoxi_score", source=source
            ),
            xinghai_score=_require_optional_non_negative_int(
                data, "xinghai_score", source=source
            ),
            realm_runs=_require_non_negative_int(data, "realm_runs", source=source),
            combat_runs=_require_non_negative_int(data, "combat_runs", source=source),
            bling_gained=_require_non_negative_int(data, "bling_gained", source=source),
            starlight_crystals_gained=_require_non_negative_int(
                data, "starlight_crystals_gained", source=source
            ),
            particles_gained=_require_non_negative_int(
                data, "particles_gained", source=source
            ),
            realm_materials_gained=_require_non_negative_int(
                data, "realm_materials_gained", source=source
            ),
            combat_materials_gained=_require_non_negative_int(
                data, "combat_materials_gained", source=source
            ),
            open_world_pickups=_require_non_negative_int(
                data, "open_world_pickups", source=source
            ),
        )


def format_duration_cn(seconds: float) -> str:
    """将非负秒数格式化为可读中文耗时文本。"""
    rounded = max(0, int(round(seconds)))
    hours, rem = divmod(rounded, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}小时{minutes}分{secs}秒"
    if minutes > 0:
        return f"{minutes}分{secs}秒"
    if rounded == 0 and seconds > 0:
        return f"{seconds:.1f}秒"
    return f"{secs}秒"


def _parse_task_summaries(
    raw_tasks: object, *, source: str
) -> tuple[RunTaskSummary, ...]:
    if not isinstance(raw_tasks, list):
        raise ContractError(f"{source}.tasks 必须是数组")
    parsed: list[RunTaskSummary] = []
    for idx, item in enumerate(raw_tasks):
        item_source = f"{source}.tasks[{idx}]"
        item_map = _require_mapping(item, source=item_source)
        raw_status = _require_str(item_map, "status", source=item_source)
        try:
            status = RunTaskStatus(raw_status)
        except ValueError as exc:
            raise ContractError(f"{item_source}.status 非法: {raw_status}") from exc
        parsed.append(
            RunTaskSummary(
                label=_require_str(item_map, "label", source=item_source),
                status=status,
                duration_secs=_require_optional_non_negative_float(
                    item_map, "duration_secs", source=item_source
                ),
                detail=_require_optional_str(item_map, "detail", source=item_source),
            )
        )
    return tuple(parsed)


def _format_metrics_lines(metrics: RunMetrics) -> tuple[str, ...]:
    prefix = "（当日汇总）" if metrics.is_day_summary else ""
    lines: list[str] = []
    score_parts: list[str] = []
    if metrics.zhaoxi_score is not None:
        score_parts.append(f"朝夕心愿 {metrics.zhaoxi_score}/500")
    if metrics.xinghai_score is not None:
        score_parts.append(f"星海日常 {metrics.xinghai_score}/500")
    if score_parts:
        lines.append(f"🎯 {prefix}{' · '.join(score_parts)}")

    energy_parts: list[str] = []
    if metrics.energy_spent > 0 or metrics.realm_runs > 0 or metrics.combat_runs > 0:
        runs_note: list[str] = []
        if metrics.realm_runs > 0:
            runs_note.append(f"幻境 {metrics.realm_runs} 次")
        if metrics.combat_runs > 0:
            runs_note.append(f"战斗 {metrics.combat_runs} 次")
        suffix = f"（{' / '.join(runs_note)}）" if runs_note else ""
        energy_parts.append(f"消耗 {metrics.energy_spent:,}{suffix}")
    if metrics.energy_remaining is not None:
        energy_parts.append(f"剩余 {metrics.energy_remaining:,}")
    if energy_parts:
        lines.append(f"⚡ {prefix}活跃能量：{' · '.join(energy_parts)}")

    yield_parts: list[str] = []
    if metrics.bling_gained > 0:
        yield_parts.append(f"噗灵 +{metrics.bling_gained:,}")
    if metrics.starlight_crystals_gained > 0:
        yield_parts.append(f"星光结晶 +{metrics.starlight_crystals_gained:,}")
    if metrics.particles_gained > 0:
        yield_parts.append(f"闪光粒子 +{metrics.particles_gained:,}")
    if metrics.realm_materials_gained > 0:
        yield_parts.append(f"幻境材料 +{metrics.realm_materials_gained:,}")
    if metrics.combat_materials_gained > 0:
        yield_parts.append(f"战斗材料 +{metrics.combat_materials_gained:,}")
    if metrics.open_world_pickups > 0:
        yield_parts.append(f"采集 +{metrics.open_world_pickups:,}")
    if yield_parts:
        lines.append(f"🎁 {prefix}{' · '.join(yield_parts)}")
    return tuple(lines)


@dataclass(frozen=True)
class RunReport:
    """``--run-report`` 冻结契约（兼容 ``RunReport v1`` 与 ``RunReport v2``）。"""

    schema_version: int
    outcome: RunOutcome
    exit_code: int
    instance_name: str
    started_at: datetime
    finished_at: datetime
    message: str
    summary_lines: tuple[str, ...]
    highlights: tuple[str, ...]
    failed_tasks: tuple[FailedTask, ...]
    diagnostics_dir: str | None
    duration_secs: float | None = None
    metrics: RunMetrics | None = None
    tasks: tuple[RunTaskSummary, ...] = ()

    @property
    def has_giant_meteor(self) -> bool:
        """本轮是否命中巨型陨星高亮。"""
        return HIGHLIGHT_GIANT_METEOR in self.highlights

    def task_status_counts(self) -> dict[str, int]:
        """按子任务状态统计计数。"""
        counts = {
            RunTaskStatus.SUCCEEDED.value: 0,
            RunTaskStatus.FAILED.value: 0,
            RunTaskStatus.SKIPPED.value: 0,
            RunTaskStatus.CANCELLED.value: 0,
        }
        for task in self.tasks:
            counts[task.status.value] += 1
        return counts

    def to_history_data(self) -> dict[str, dict[str, object]]:
        """生成符合 AUTO-MAS ``HistoryWrite.data`` 约束的统计字典（零私有账本数据）。"""
        data: dict[str, dict[str, object]] = {
            "report_schema_version": {
                "kind": "snapshot",
                "value": self.schema_version,
            }
        }
        if self.duration_secs is not None:
            data["duration_secs"] = {
                "kind": "counter",
                "value": round(self.duration_secs, 2),
            }
        if self.highlights:
            data["highlights"] = {
                "kind": "snapshot",
                "value": list(self.highlights),
            }
        if self.metrics is not None:
            metrics = self.metrics
            data["is_day_summary"] = {
                "kind": "snapshot",
                "value": metrics.is_day_summary,
            }
            for key, val in (
                ("energy_spent", metrics.energy_spent),
                ("realm_runs", metrics.realm_runs),
                ("combat_runs", metrics.combat_runs),
                ("bling_gained", metrics.bling_gained),
                ("starlight_crystals_gained", metrics.starlight_crystals_gained),
                ("particles_gained", metrics.particles_gained),
                ("realm_materials_gained", metrics.realm_materials_gained),
                ("combat_materials_gained", metrics.combat_materials_gained),
                ("open_world_pickups", metrics.open_world_pickups),
            ):
                data[key] = {"kind": "counter", "value": val}
            for key, opt_val in (
                ("energy_remaining", metrics.energy_remaining),
                ("zhaoxi_score", metrics.zhaoxi_score),
                ("xinghai_score", metrics.xinghai_score),
            ):
                if opt_val is not None:
                    data[key] = {"kind": "snapshot", "value": opt_val}
        if self.tasks:
            data["task_counts"] = {
                "kind": "counter",
                "value": self.task_status_counts(),
            }
            data["task_summaries"] = {
                "kind": "snapshot",
                "value": [
                    {
                        "label": task.label,
                        "status": task.status.value,
                        "duration_secs": task.duration_secs,
                        "detail": task.detail,
                    }
                    for task in self.tasks
                ],
            }
        return data

    def to_history_status(self) -> HistoryStatusValue:
        """将运行结果映射为 AUTO-MAS 历史记录状态。"""
        if self.outcome is RunOutcome.SUCCEEDED:
            return "success"
        if self.outcome is RunOutcome.CANCELLED:
            return "cancelled"
        return "error"

    def failure_signature(self) -> str:
        """生成失败原因指纹，用于退出码 ``1`` 的去重重试判定。"""
        details = "; ".join(
            f"{task.label.strip()}:{task.detail.strip()}" for task in self.failed_tasks
        )
        return f"{self.message.strip()}|{details}"

    def to_notification_details(self) -> tuple[str, ...]:
        """提取适合通知正文与调度台摘要展示的结构化要点行。"""
        details: list[str] = []
        if self.metrics is not None:
            metric_lines = _format_metrics_lines(self.metrics)
            if metric_lines:
                details.extend(metric_lines)
            else:
                details.extend(
                    f"📋 {line}" for line in self.summary_lines if line.strip()
                )
        else:
            details.extend(f"📋 {line}" for line in self.summary_lines if line.strip())
        if self.duration_secs is not None:
            details.append(f"⏱ 耗时：{format_duration_cn(self.duration_secs)}")
        if self.tasks:
            counts = self.task_status_counts()
            parts = [f"完成 {counts['succeeded']}"]
            if counts["failed"]:
                parts.append(f"失败 {counts['failed']}")
            if counts["skipped"]:
                parts.append(f"跳过 {counts['skipped']}")
            if counts["cancelled"]:
                parts.append(f"取消 {counts['cancelled']}")
            details.append(f"✅ 子任务：{' / '.join(parts)}")
        for item in self.highlights:
            label = HIGHLIGHT_LABELS.get(item, item)
            details.append(f"🌟 {label}")
        for task in self.failed_tasks:
            detail = f"（{task.detail}）" if task.detail.strip() else ""
            details.append(f"❌ 未完成：{task.label}{detail}")
        return tuple(details)

    def to_log_lines(self) -> list[str]:
        """将运行报告格式化为可读的中文摘要行列表。"""
        lines = [
            f"运行结果：{self.outcome.value}（退出码 {self.exit_code}，schema v{self.schema_version}）",
            f"实例：{self.instance_name}",
            f"说明：{self.message}",
        ]
        if self.duration_secs is not None:
            lines.append(f"耗时：{format_duration_cn(self.duration_secs)}")
        if self.metrics is not None:
            metric_lines = _format_metrics_lines(self.metrics)
            if metric_lines:
                lines.append("统计：")
                lines.extend(f"  - {line}" for line in metric_lines)
        elif self.summary_lines:
            lines.append("摘要：")
            lines.extend(f"  - {line}" for line in self.summary_lines)
        if self.tasks:
            lines.append("子任务明细：")
            for task in self.tasks:
                dur = (
                    f"（{format_duration_cn(task.duration_secs)}）"
                    if task.duration_secs is not None
                    else ""
                )
                extra = f" - {task.detail}" if task.detail else ""
                lines.append(f"  - [{task.status.value}] {task.label}{dur}{extra}")
        if self.highlights:
            labels = [HIGHLIGHT_LABELS.get(item, item) for item in self.highlights]
            lines.append(f"亮点：{'、'.join(labels)}")
        if self.failed_tasks:
            lines.append("未完成任务：")
            lines.extend(
                f"  - {task.label}: {task.detail}" for task in self.failed_tasks
            )
        if self.diagnostics_dir:
            lines.append(f"诊断目录：{self.diagnostics_dir}")
        return lines

    @classmethod
    def from_json(
        cls, raw: str | bytes, *, source: str = "<run-report>"
    ) -> RunReport:
        """严格解析运行报告 JSON（兼容 v1 与 v2）并核对退出码一致性。"""
        data = _require_mapping(parse_strict_json(raw, source=source), source=source)
        version = _require_schema_version(
            data, source=source, allowed=SUPPORTED_RUN_REPORT_VERSIONS
        )
        raw_outcome = _require_str(data, "outcome", source=source)
        try:
            outcome = RunOutcome(raw_outcome)
        except ValueError as exc:
            raise ContractError(f"{source}.outcome 非法: {raw_outcome}") from exc
        exit_code = _require_int(data, "exit_code", source=source)
        expected_code = OUTCOME_TO_EXIT_CODE[outcome]
        if exit_code != expected_code:
            raise ContractError(
                f"{source}.exit_code 与 outcome 不一致: {exit_code} != {expected_code}"
            )
        instance_name = _require_str(data, "instance_name", source=source)
        started_at = _require_aware_datetime(data, "started_at", source=source)
        finished_at = _require_aware_datetime(data, "finished_at", source=source)
        if finished_at < started_at:
            raise ContractError(f"{source}.finished_at 早于 started_at")
        message = _require_str(data, "message", source=source, allow_empty=True)
        summary_lines = _require_str_tuple(data, "summary_lines", source=source)
        highlights = _require_str_tuple(data, "highlights", source=source)
        raw_failed = data.get("failed_tasks")
        if not isinstance(raw_failed, list):
            raise ContractError(f"{source}.failed_tasks 必须是数组")
        failed_tasks: list[FailedTask] = []
        for idx, item in enumerate(raw_failed):
            item_map = _require_mapping(item, source=f"{source}.failed_tasks[{idx}]")
            failed_tasks.append(
                FailedTask(
                    label=_require_str(
                        item_map, "label", source=f"{source}.failed_tasks[{idx}]"
                    ),
                    detail=_require_str(
                        item_map,
                        "detail",
                        source=f"{source}.failed_tasks[{idx}]",
                        allow_empty=True,
                    ),
                )
            )
        diagnostics_dir = _require_optional_str(
            data, "diagnostics_dir", source=source
        )

        duration_secs: float | None = None
        metrics: RunMetrics | None = None
        tasks: tuple[RunTaskSummary, ...] = ()
        if version == RUN_REPORT_V2_SCHEMA_VERSION:
            duration_secs = _require_non_negative_float(
                data, "duration_secs", source=source
            )
            raw_metrics = data.get("metrics")
            if raw_metrics is not None:
                metrics = RunMetrics.from_mapping(
                    _require_mapping(raw_metrics, source=f"{source}.metrics"),
                    source=f"{source}.metrics",
                )
            tasks = _parse_task_summaries(data.get("tasks"), source=source)
        else:
            if "duration_secs" in data and data["duration_secs"] is not None:
                duration_secs = _require_non_negative_float(
                    data, "duration_secs", source=source
                )
            if "metrics" in data and data["metrics"] is not None:
                metrics = RunMetrics.from_mapping(
                    _require_mapping(data["metrics"], source=f"{source}.metrics"),
                    source=f"{source}.metrics",
                )
            if "tasks" in data and data["tasks"] is not None:
                tasks = _parse_task_summaries(data["tasks"], source=source)

        return cls(
            schema_version=version,
            outcome=outcome,
            exit_code=exit_code,
            instance_name=instance_name,
            started_at=started_at,
            finished_at=finished_at,
            message=message,
            summary_lines=summary_lines,
            highlights=highlights,
            failed_tasks=tuple(failed_tasks),
            diagnostics_dir=diagnostics_dir,
            duration_secs=duration_secs,
            metrics=metrics,
            tasks=tasks,
        )

    @classmethod
    def from_file(cls, path: Path) -> RunReport:
        """从磁盘严格读取运行报告文件。"""
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise ContractError(f"读取运行报告失败 {path}: {exc}") from exc
        return cls.from_json(raw, source=str(path))


@dataclass(frozen=True)
class UpdateCheckResult:
    """``--check-update`` 公开输出契约（``UpdateCheckResult v1``）。"""

    schema_version: int
    status: UpdateCheckStatus
    current_version: str
    latest_version: str
    has_update: bool
    source: str | None
    channel: str
    update_type: str | None
    asset_name: str | None
    asset_size: int | None
    sha256: str | None
    download_url: str | None
    release_note: str
    error_code: int | None = None
    error_message: str | None = None

    @classmethod
    def from_json(
        cls, raw: str | bytes, *, source: str = "--check-update stdout"
    ) -> UpdateCheckResult:
        """严格解析 ``--check-update`` JSON 响应。"""
        data = _require_mapping(parse_strict_json(raw, source=source), source=source)
        version = _require_schema_version(
            data, source=source, allowed=frozenset({UPDATE_SCHEMA_VERSION})
        )
        raw_status = _require_str(data, "status", source=source)
        try:
            status = UpdateCheckStatus(raw_status)
        except ValueError as exc:
            raise ContractError(f"{source}.status 非法: {raw_status}") from exc
        has_update = _require_bool(data, "has_update", source=source)
        expected_status = (
            UpdateCheckStatus.UPDATE_AVAILABLE
            if has_update
            else UpdateCheckStatus.UP_TO_DATE
        )
        if status is not expected_status:
            raise ContractError(
                f"{source}.status 与 has_update 不一致: {status.value} vs {has_update}"
            )
        raw_error_code = data.get("error_code")
        if raw_error_code is not None and type(raw_error_code) is not int:
            raise ContractError(f"{source}.error_code 必须是整数或 null")
        return cls(
            schema_version=version,
            status=status,
            current_version=_require_str(data, "current_version", source=source),
            latest_version=_require_str(data, "latest_version", source=source),
            has_update=has_update,
            source=_require_optional_str(data, "source", source=source),
            channel=_require_str(data, "channel", source=source),
            update_type=_require_optional_str(data, "update_type", source=source),
            asset_name=_require_optional_str(data, "asset_name", source=source),
            asset_size=_require_optional_non_negative_int(
                data, "asset_size", source=source
            ),
            sha256=_require_optional_str(data, "sha256", source=source),
            download_url=_require_optional_str(data, "download_url", source=source),
            release_note=_require_str(
                data, "release_note", source=source, allow_empty=True
            ),
            error_code=raw_error_code,
            error_message=_require_optional_str(
                data, "error_message", source=source
            ),
        )


@dataclass(frozen=True)
class UpdateApplyResult:
    """``--apply-update`` 公开输出契约（``UpdateApplyResult v1``）。"""

    schema_version: int
    status: UpdateApplyStatus
    current_version: str
    previous_version: str
    target_version: str | None
    source: str | None
    channel: str
    update_type: str | None
    restart_required: bool
    message: str

    def expected_exit_code(self) -> int:
        """返回与当前状态匹配的冻结退出码。"""
        if self.status is UpdateApplyStatus.UP_TO_DATE:
            return 0
        if self.status is UpdateApplyStatus.UPDATED:
            return 10 if self.restart_required else 0
        return 1

    @classmethod
    def from_json(
        cls, raw: str | bytes, *, source: str = "--apply-update stdout"
    ) -> UpdateApplyResult:
        """严格解析 ``--apply-update`` JSON 响应。"""
        data = _require_mapping(parse_strict_json(raw, source=source), source=source)
        version = _require_schema_version(
            data, source=source, allowed=frozenset({UPDATE_SCHEMA_VERSION})
        )
        raw_status = _require_str(data, "status", source=source)
        try:
            status = UpdateApplyStatus(raw_status)
        except ValueError as exc:
            raise ContractError(f"{source}.status 非法: {raw_status}") from exc
        return cls(
            schema_version=version,
            status=status,
            current_version=_require_str(data, "current_version", source=source),
            previous_version=_require_str(data, "previous_version", source=source),
            target_version=_require_optional_str(
                data, "target_version", source=source
            ),
            source=_require_optional_str(data, "source", source=source),
            channel=_require_str(data, "channel", source=source),
            update_type=_require_optional_str(data, "update_type", source=source),
            restart_required=_require_bool(data, "restart_required", source=source),
            message=_require_str(data, "message", source=source, allow_empty=True),
        )


@dataclass(frozen=True)
class TaskProgressItem:
    """``GET /api/maa/state`` 中 ``task_run_state`` 的单个子任务进度项。"""

    task_id: str
    status: str
    order: int


@dataclass(frozen=True)
class InstanceRuntimeState:
    """``GET /api/maa/state`` 中目标实例的运行时快照。"""

    instance_id: str
    is_running: bool
    connected: bool
    resource_loaded: bool
    tasker_inited: bool
    progress_signature: str
    overall_status: str | None = None
    task_items: tuple[TaskProgressItem, ...] = ()


@dataclass(frozen=True)
class RuntimeLogEntry:
    """``GET /api/logs`` 中的单条实时日志。"""

    entry_id: str
    timestamp: str
    level: str
    message: str


def parse_instance_list(raw: str | bytes) -> tuple[str, ...]:
    """严格解析 ``--list-instances`` 输出的 JSON 字符串数组。

    Args:
        raw: stdout 文本或字节流。

    Returns:
        保序且唯一的实例名称元组。

    Raises:
        ContractError: 输出不是合法的非空唯一字符串数组。
    """
    payload = parse_strict_json(raw, source="--list-instances stdout")
    if not isinstance(payload, list):
        raise ContractError("--list-instances 输出必须是 JSON 数组")
    seen: set[str] = set()
    names: list[str] = []
    for idx, item in enumerate(payload):
        if not isinstance(item, str) or not item.strip():
            raise ContractError(f"--list-instances[{idx}] 必须是非空字符串")
        if item in seen:
            raise ContractError(f"--list-instances 存在重名实例: {item}")
        seen.add(item)
        names.append(item)
    return tuple(names)


def _parse_task_run_state(
    raw_state: object, *, source: str
) -> tuple[str | None, tuple[TaskProgressItem, ...]]:
    """从 ``task_run_state`` 提取整体状态与保序子任务进度列表。"""
    if raw_state is None:
        return None, ()
    state = _require_mapping(raw_state, source=source)
    raw_overall = state.get("overall_status")
    if raw_overall is not None and not isinstance(raw_overall, str):
        raise ContractError(f"{source}.overall_status 必须是字符串或 null")
    overall_status = raw_overall.strip() or None if isinstance(raw_overall, str) else None

    raw_statuses = state.get("statuses")
    statuses: dict[str, str] = {}
    if raw_statuses is not None:
        status_map = _require_mapping(raw_statuses, source=f"{source}.statuses")
        for key, value in status_map.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise ContractError(f"{source}.statuses 键值必须均为字符串")
            cleaned_key = key.strip()
            if cleaned_key:
                statuses[cleaned_key] = value.strip().lower() or "idle"

    mappings: dict[str, str] = {}
    raw_mappings = state.get("mappings")
    if raw_mappings is not None:
        mapping_obj = _require_mapping(raw_mappings, source=f"{source}.mappings")
        for key, value in mapping_obj.items():
            if isinstance(value, str) and value.strip():
                mappings[str(key)] = value.strip()

    ordered_ids: list[str] = []
    seen: set[str] = set()
    raw_pending = state.get("pending_task_ids")
    if raw_pending is not None:
        if not isinstance(raw_pending, list):
            raise ContractError(f"{source}.pending_task_ids 必须是数组")
        for item in raw_pending:
            mapped = mappings.get(str(item))
            if mapped and mapped not in seen:
                seen.add(mapped)
                ordered_ids.append(mapped)

    for task_id in sorted(statuses):
        if task_id not in seen:
            seen.add(task_id)
            ordered_ids.append(task_id)

    items = tuple(
        TaskProgressItem(
            task_id=task_id,
            status=statuses.get(task_id, "pending"),
            order=index,
        )
        for index, task_id in enumerate(ordered_ids, start=1)
    )
    return overall_status, items


def parse_maa_state(
    raw: str | bytes, *, instance_id: str
) -> InstanceRuntimeState | None:
    """从 ``GET /api/maa/state`` 响应中提取目标实例状态。

    实例尚未初始化时返回 ``None``；响应结构非法时抛出 :class:`ContractError`。
    """
    data = _require_mapping(
        parse_strict_json(raw, source=STATE_PATH), source=STATE_PATH
    )
    instances = _require_mapping(data.get("instances"), source=f"{STATE_PATH}.instances")
    entry_raw = instances.get(instance_id)
    if entry_raw is None:
        return None
    entry = _require_mapping(entry_raw, source=f"{STATE_PATH}.instances[{instance_id}]")
    task_run_state = entry.get("task_run_state")
    overall_status, task_items = _parse_task_run_state(
        task_run_state,
        source=f"{STATE_PATH}.instances[{instance_id}].task_run_state",
    )
    signature = json.dumps(
        {
            "is_running": entry.get("is_running"),
            "connected": entry.get("connected"),
            "resource_loaded": entry.get("resource_loaded"),
            "tasker_inited": entry.get("tasker_inited"),
            "task_run_state": task_run_state,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return InstanceRuntimeState(
        instance_id=instance_id,
        is_running=bool(entry.get("is_running")),
        connected=bool(entry.get("connected")),
        resource_loaded=bool(entry.get("resource_loaded")),
        tasker_inited=bool(entry.get("tasker_inited")),
        progress_signature=signature,
        overall_status=overall_status,
        task_items=task_items,
    )


def parse_logs_delta(
    raw: str | bytes,
    *,
    instance_id: str,
    seen_ids: frozenset[str],
) -> tuple[tuple[RuntimeLogEntry, ...], frozenset[str]]:
    """从 ``GET /api/logs`` 响应提取目标实例的新增日志条目。"""
    data = _require_mapping(parse_strict_json(raw, source=LOGS_PATH), source=LOGS_PATH)
    raw_entries = data.get(instance_id)
    if raw_entries is None:
        return (), seen_ids
    if not isinstance(raw_entries, list):
        raise ContractError(f"{LOGS_PATH}[{instance_id}] 必须是日志数组")
    added: list[RuntimeLogEntry] = []
    updated_seen = set(seen_ids)
    for idx, item in enumerate(raw_entries):
        item_map = _require_mapping(item, source=f"{LOGS_PATH}[{instance_id}][{idx}]")
        entry_id = _require_str(
            item_map, "id", source=f"{LOGS_PATH}[{instance_id}][{idx}]"
        )
        if entry_id in updated_seen:
            continue
        updated_seen.add(entry_id)
        added.append(
            RuntimeLogEntry(
                entry_id=entry_id,
                timestamp=_require_str(
                    item_map,
                    "timestamp",
                    source=f"{LOGS_PATH}[{instance_id}][{idx}]",
                    allow_empty=True,
                ),
                level=_require_str(
                    item_map,
                    "type",
                    source=f"{LOGS_PATH}[{instance_id}][{idx}]",
                    allow_empty=True,
                ),
                message=_require_str(
                    item_map,
                    "message",
                    source=f"{LOGS_PATH}[{instance_id}][{idx}]",
                    allow_empty=True,
                ),
            )
        )
    return tuple(added), frozenset(updated_seen)


def build_autostart_args(
    *,
    instance_name: str,
    control_file: Path,
    run_report: Path,
    report_version: int = RUN_REPORT_V2_SCHEMA_VERSION,
) -> tuple[str, ...]:
    """构造 MaaNikki 自动运行 CLI 参数（默认协商 ``RunReport v2``，兼容旧版回落 v1）。"""
    if not instance_name.strip():
        raise ContractError("实例名称不能为空")
    if report_version not in SUPPORTED_RUN_REPORT_VERSIONS:
        raise ContractError(f"不支持的运行报告版本: {report_version}")
    args = [
        "--autostart",
        "--instance",
        instance_name,
        "--quit-after-run",
        "--control-file",
        str(control_file),
        "--run-report",
        str(run_report),
    ]
    if report_version != SCHEMA_VERSION:
        args.extend(["--run-report-version", str(report_version)])
    return tuple(args)


def build_check_update_args(
    *,
    source: UpdateSource = UpdateSource.AUTO,
    channel: UpdateChannel = UpdateChannel.STABLE,
) -> tuple[str, ...]:
    """构造无头 ``--check-update`` CLI 参数（绝不携带凭据）。"""
    return (
        "--check-update",
        "--update-source",
        source.value,
        "--update-channel",
        channel.value,
    )


def build_apply_update_args(
    *,
    source: UpdateSource = UpdateSource.AUTO,
    channel: UpdateChannel = UpdateChannel.STABLE,
) -> tuple[str, ...]:
    """构造无头 ``--apply-update`` CLI 参数（绝不携带凭据）。"""
    return (
        "--apply-update",
        "--update-source",
        source.value,
        "--update-channel",
        channel.value,
    )


def validate_proxy_url_or_empty(value: str) -> str:
    """校验更新代理 URL 为空或合法 http/https/socks5 地址。"""
    cleaned = value.strip()
    if not cleaned:
        return ""
    if any(ch.isspace() or ord(ch) < 32 for ch in cleaned):
        raise ValueError("更新代理 URL 不能包含空白或控制字符")
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in _ALLOWED_PROXY_SCHEMES or not parsed.hostname:
        raise ValueError(
            "更新代理 URL 必须以 http://、https://、socks5:// 或 socks5h:// 开头并包含主机名"
        )
    return cleaned


def build_list_instances_args() -> tuple[str, ...]:
    """构造 MaaNikki 实例枚举 CLI 参数。"""
    return ("--list-instances",)


def game_day_string(moment: datetime) -> str:
    """按东四区游戏日返回 ``YYYY-MM-DD`` 字符串（与 AUTO-MAS ``UTC4`` 口径一致）。"""
    return moment.astimezone(GAME_DAY_TZ).date().isoformat()


def validate_iso_date_or_empty(value: str) -> str:
    """校验日期字符串为空或合法 ISO ``YYYY-MM-DD`` 格式。"""
    cleaned = value.strip()
    if not cleaned:
        return ""
    try:
        parsed = date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError(f"上次代理日期格式必须为 YYYY-MM-DD: {value!r}") from exc
    return parsed.isoformat()


def effective_daily_proxy_times(
    *,
    last_proxy_date: str,
    proxy_times: int,
    current_date: str,
) -> int:
    """返回指定游戏日下实际已计入的代理次数；跨日自动归零。"""
    if last_proxy_date.strip() != current_date.strip():
        return 0
    return max(0, proxy_times)


def detect_unsupported_cli_flag(text: str, *, flag: str) -> bool:
    """识别旧版 MaaNikki 对公开 CLI 参数报出的不支持/未知参数输出。"""
    lowered = text.lower()
    if not lowered.strip():
        return False
    has_pattern = any(pattern in lowered for pattern in _UNSUPPORTED_CLI_PATTERNS)
    if not has_pattern:
        return False
    return flag.lower() in lowered or "option" in lowered or "argument" in lowered or "参数" in lowered or "选项" in lowered


def format_upgrade_hint(*, flag: str, detail: str = "") -> str:
    """生成清晰的 MaaNikki 公开契约升级引导文案。"""
    base = (
        f"当前 MaaNikki 版本不支持或未正确实现公开自动化参数 {flag}，"
        "请升级至最新版 MaaNikki"
    )
    cleaned = detail.strip()
    return f"{base}（原始输出：{cleaned}）" if cleaned else base


def sanitize_notification_image_id(raw: str) -> str:
    """将任意标识规范为符合 ``NotificationImage`` 语法的资源 ID。"""
    cleaned = _IMAGE_ID_INVALID_RE.sub("-", raw).strip("-._")
    if not cleaned or not cleaned[0].isascii() or not cleaned[0].isalnum():
        cleaned = f"img-{cleaned}" if cleaned else "img-diag"
    return cleaned[:64]
