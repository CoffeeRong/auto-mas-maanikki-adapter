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

PLUGIN_ID = "maanikki_adapter"
SCRIPT_TYPE_KEY = "MaaNikki"
SCHEMA_VERSION = 1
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


def _require_schema_version(data: Mapping[str, object], *, source: str) -> int:
    version = _require_int(data, "schema_version", source=source)
    if version != SCHEMA_VERSION:
        raise ContractError(
            f"{source}.schema_version 不受支持: {version}（期望 {SCHEMA_VERSION}）"
        )
    return version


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
class RunReport:
    """``--run-report`` 冻结契约（``RunReport v1``）。"""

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

    @property
    def has_giant_meteor(self) -> bool:
        """本轮是否命中巨型陨星高亮。"""
        return HIGHLIGHT_GIANT_METEOR in self.highlights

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
        details: list[str] = [f"📋 {line}" for line in self.summary_lines if line.strip()]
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
            f"运行结果：{self.outcome.value}（退出码 {self.exit_code}）",
            f"实例：{self.instance_name}",
            f"说明：{self.message}",
        ]
        if self.summary_lines:
            lines.append("摘要：")
            lines.extend(f"  - {line}" for line in self.summary_lines)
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
        """严格解析运行报告 JSON 并核对退出码一致性。"""
        data = _require_mapping(parse_strict_json(raw, source=source), source=source)
        version = _require_schema_version(data, source=source)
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
        raw_diag = data.get("diagnostics_dir")
        if raw_diag is not None and not isinstance(raw_diag, str):
            raise ContractError(f"{source}.diagnostics_dir 必须是字符串或 null")
        diagnostics_dir = (
            raw_diag.strip() or None if isinstance(raw_diag, str) else None
        )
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
class InstanceRuntimeState:
    """``GET /api/maa/state`` 中目标实例的运行时快照。"""

    instance_id: str
    is_running: bool
    connected: bool
    resource_loaded: bool
    tasker_inited: bool
    progress_signature: str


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
) -> tuple[str, ...]:
    """构造 MaaNikki 自动运行 CLI 参数。"""
    if not instance_name.strip():
        raise ContractError("实例名称不能为空")
    return (
        "--autostart",
        "--instance",
        instance_name,
        "--quit-after-run",
        "--control-file",
        str(control_file),
        "--run-report",
        str(run_report),
    )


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
