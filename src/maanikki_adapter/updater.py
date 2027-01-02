"""L1：MaaNikki 无头更新检查/应用与 RESTART_REQUIRED 闭环衔接。"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from auto_mas_core.utils import ProcessManager, get_logger, sanitize_log_message

from .contract import (
    LOGGER_NAME,
    ContractError,
    UpdateApplyResult,
    UpdateApplyStatus,
    UpdateChannel,
    UpdateCheckResult,
    UpdateMode,
    UpdateSource,
    build_apply_update_args,
    build_check_update_args,
    detect_unsupported_cli_flag,
    format_upgrade_hint,
)
from .session import ProcessManagerFactory, SessionError

logger = get_logger(LOGGER_NAME)

DEFAULT_CHECK_UPDATE_TIMEOUT_SECONDS = 30.0
DEFAULT_APPLY_UPDATE_TIMEOUT_SECONDS = 600.0
ENV_MIRRORCHYAN_CDK = "MAANIKKI_MIRRORCHYAN_CDK"
ENV_GITHUB_PAT = "MAANIKKI_GITHUB_PAT"
ENV_UPDATE_PROXY = "MAANIKKI_UPDATE_PROXY"

UpdateCheckFn = Callable[..., Awaitable[UpdateCheckResult]]
UpdateApplyFn = Callable[..., Awaitable[UpdateApplyResult]]


class UpdateContractError(SessionError):
    """无头更新输出 JSON 损坏、版本不兼容或退出码与状态不一致。"""


@dataclass(frozen=True)
class UpdatePrepOutcome:
    """运行前托管更新检查/应用汇总结果。"""

    status: Literal[
        "disabled",
        "up_to_date",
        "update_available",
        "updated",
        "warned",
        "failed",
    ]
    summary: str
    target_version: str | None = None
    applied: bool = False
    blocking_error: str | None = None


def _default_process_manager() -> ProcessManager:
    return ProcessManager(reseek_target=False)


def build_update_env(
    *,
    mirror_chyan_cdk: str = "",
    github_pat: str = "",
    proxy_url: str = "",
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """构造无头更新子进程环境变量（凭据仅走 env，严禁出现在 argv 或日志）。"""
    env = dict(base_env if base_env is not None else os.environ)
    for key in (ENV_MIRRORCHYAN_CDK, ENV_GITHUB_PAT, ENV_UPDATE_PROXY):
        env.pop(key, None)
    if mirror_chyan_cdk.strip():
        env[ENV_MIRRORCHYAN_CDK] = mirror_chyan_cdk.strip()
    if github_pat.strip():
        env[ENV_GITHUB_PAT] = github_pat.strip()
    if proxy_url.strip():
        env[ENV_UPDATE_PROXY] = proxy_url.strip()
    return env


async def _run_update_cli(
    *,
    exe_path: Path,
    flag: str,
    args: tuple[str, ...],
    env: Mapping[str, str],
    timeout_seconds: float,
    process_manager_factory: ProcessManagerFactory | None = None,
) -> tuple[int, bytes, bytes]:
    if not exe_path.is_file():
        raise SessionError(f"未找到 MaaNikki 可执行文件: {exe_path}")
    factory = process_manager_factory or _default_process_manager
    manager = factory()
    try:
        await manager.open_process(
            exe_path,
            *args,
            cwd=exe_path.parent,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            owned=True,
            env=dict(env),
        )
        proc = manager.launched_process
        if proc is None:
            raise SessionError(f"无法取得 {flag} 子进程句柄")
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(),
                timeout=timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            raise SessionError(
                f"调用 {flag} 超时（>{timeout_seconds:g}s）。"
                f"{format_upgrade_hint(flag=flag)}"
            ) from exc
        return int(proc.returncode or 0), stdout_bytes, stderr_bytes
    finally:
        try:
            if await manager.is_running():
                await manager.kill()
            else:
                await manager.clear()
        except Exception as exc:
            logger.warning(f"清理 {flag} 进程失败: {exc}")


async def check_update(
    *,
    exe_path: Path,
    source: UpdateSource = UpdateSource.AUTO,
    channel: UpdateChannel = UpdateChannel.STABLE,
    env: Mapping[str, str] | None = None,
    timeout_seconds: float = DEFAULT_CHECK_UPDATE_TIMEOUT_SECONDS,
    process_manager_factory: ProcessManagerFactory | None = None,
) -> UpdateCheckResult:
    """调用 MaaNikki ``--check-update`` 并严格解析公开 JSON 契约。"""
    args = build_check_update_args(source=source, channel=channel)
    returncode, stdout_bytes, stderr_bytes = await _run_update_cli(
        exe_path=exe_path,
        flag="--check-update",
        args=args,
        env=env if env is not None else os.environ,
        timeout_seconds=timeout_seconds,
        process_manager_factory=process_manager_factory,
    )
    if returncode != 0:
        err_text = stderr_bytes.decode("utf-8", errors="replace").strip()
        out_text = stdout_bytes.decode("utf-8", errors="replace").strip()
        combined = "\n".join(part for part in (err_text, out_text) if part)
        detail = sanitize_log_message(combined) if combined else "无错误输出"
        if detect_unsupported_cli_flag(combined, flag="--check-update"):
            raise SessionError(
                format_upgrade_hint(flag="--check-update", detail=detail)
            )
        raise SessionError(f"--check-update 执行失败（退出码 {returncode}）: {detail}")
    try:
        return UpdateCheckResult.from_json(stdout_bytes)
    except ContractError as exc:
        raise UpdateContractError(
            f"--check-update 输出契约损坏或版本不兼容: {exc}"
        ) from exc


async def apply_update(
    *,
    exe_path: Path,
    source: UpdateSource = UpdateSource.AUTO,
    channel: UpdateChannel = UpdateChannel.STABLE,
    env: Mapping[str, str] | None = None,
    timeout_seconds: float = DEFAULT_APPLY_UPDATE_TIMEOUT_SECONDS,
    process_manager_factory: ProcessManagerFactory | None = None,
) -> UpdateApplyResult:
    """调用 MaaNikki ``--apply-update`` 并核对退出码与 JSON 契约一致性。"""
    args = build_apply_update_args(source=source, channel=channel)
    returncode, stdout_bytes, stderr_bytes = await _run_update_cli(
        exe_path=exe_path,
        flag="--apply-update",
        args=args,
        env=env if env is not None else os.environ,
        timeout_seconds=timeout_seconds,
        process_manager_factory=process_manager_factory,
    )
    if returncode not in (0, 1, 10):
        err_text = stderr_bytes.decode("utf-8", errors="replace").strip()
        detail = sanitize_log_message(err_text) if err_text else "无错误输出"
        if detect_unsupported_cli_flag(err_text, flag="--apply-update"):
            raise SessionError(
                format_upgrade_hint(flag="--apply-update", detail=detail)
            )
        raise SessionError(f"--apply-update 返回异常退出码 {returncode}: {detail}")

    if not stdout_bytes.strip():
        err_text = stderr_bytes.decode("utf-8", errors="replace").strip()
        detail = sanitize_log_message(err_text) if err_text else "无输出"
        if detect_unsupported_cli_flag(err_text, flag="--apply-update"):
            raise SessionError(
                format_upgrade_hint(flag="--apply-update", detail=detail)
            )
        raise SessionError(
            f"--apply-update 未输出有效 JSON（退出码 {returncode}）: {detail}"
        )
    try:
        result = UpdateApplyResult.from_json(stdout_bytes)
    except ContractError as exc:
        err_text = stderr_bytes.decode("utf-8", errors="replace").strip()
        out_text = stdout_bytes.decode("utf-8", errors="replace").strip()
        combined = "\n".join(part for part in (err_text, out_text) if part)
        if detect_unsupported_cli_flag(combined, flag="--apply-update"):
            raise SessionError(
                format_upgrade_hint(
                    flag="--apply-update",
                    detail=sanitize_log_message(combined),
                )
            ) from exc
        raise UpdateContractError(
            f"--apply-update 输出契约损坏或版本不兼容: {exc}"
        ) from exc

    expected_code = result.expected_exit_code()
    if returncode != expected_code:
        raise UpdateContractError(
            f"--apply-update 退出码与状态不一致: 退出码 {returncode} != 期望 {expected_code}"
        )
    if result.status is UpdateApplyStatus.FAILED:
        raise SessionError(
            f"MaaNikki 自动更新失败: {sanitize_log_message(result.message)}"
        )
    return result


async def prepare_managed_update(
    *,
    exe_path: Path,
    mode: UpdateMode,
    source: UpdateSource,
    channel: UpdateChannel,
    mirror_chyan_cdk: str = "",
    github_pat: str = "",
    proxy_url: str = "",
    check_fn: UpdateCheckFn | None = None,
    apply_fn: UpdateApplyFn | None = None,
    process_manager_factory: ProcessManagerFactory | None = None,
) -> UpdatePrepOutcome:
    """在自动代理启动前按托管更新策略执行检查或无头更新。"""
    if mode is UpdateMode.OFF:
        return UpdatePrepOutcome(status="disabled", summary="已关闭托管自动更新")

    env = build_update_env(
        mirror_chyan_cdk=mirror_chyan_cdk,
        github_pat=github_pat,
        proxy_url=proxy_url,
    )
    checker = check_fn or check_update
    applier = apply_fn or apply_update

    try:
        check_res = await checker(
            exe_path=exe_path,
            source=source,
            channel=channel,
            env=env,
            process_manager_factory=process_manager_factory,
        )
    except UpdateContractError as exc:
        msg = f"检查 MaaNikki 更新失败：{exc}"
        return UpdatePrepOutcome(
            status="failed",
            summary=msg,
            blocking_error=msg,
        )
    except SessionError as exc:
        msg = f"检查 MaaNikki 更新失败：{exc}"
        return UpdatePrepOutcome(status="warned", summary=f"{msg}（继续使用当前版本）")

    if not check_res.has_update:
        return UpdatePrepOutcome(
            status="up_to_date",
            summary=f"MaaNikki 已是最新（{check_res.current_version}）",
        )

    if mode is UpdateMode.CHECK_ONLY:
        return UpdatePrepOutcome(
            status="update_available",
            summary=(
                f"检测到 MaaNikki 新版本 {check_res.latest_version}"
                f"（当前 {check_res.current_version}，仅检查不自动安装）"
            ),
            target_version=check_res.latest_version,
        )

    try:
        apply_res = await applier(
            exe_path=exe_path,
            source=source,
            channel=channel,
            env=env,
            process_manager_factory=process_manager_factory,
        )
    except UpdateContractError as exc:
        msg = f"应用 MaaNikki 更新失败（目标 {check_res.latest_version}）：{exc}"
        return UpdatePrepOutcome(
            status="failed",
            summary=msg,
            target_version=check_res.latest_version,
            blocking_error=msg,
        )
    except SessionError as exc:
        msg = f"应用 MaaNikki 更新失败（目标 {check_res.latest_version}）：{exc}"
        return UpdatePrepOutcome(
            status="warned",
            summary=f"{msg}（保留当前版本继续执行）",
            target_version=check_res.latest_version,
        )

    if apply_res.status is UpdateApplyStatus.UPDATED:
        return UpdatePrepOutcome(
            status="updated",
            summary=(
                f"已自动更新 MaaNikki：{apply_res.previous_version} → "
                f"{apply_res.current_version}（随后以新版启动）"
            ),
            target_version=apply_res.current_version,
            applied=True,
        )
    return UpdatePrepOutcome(
        status="up_to_date",
        summary=f"MaaNikki 已是最新（{apply_res.current_version}）",
    )


async def try_apply_update_for_restart(
    *,
    exe_path: Path,
    mode: UpdateMode,
    source: UpdateSource,
    channel: UpdateChannel,
    mirror_chyan_cdk: str = "",
    github_pat: str = "",
    proxy_url: str = "",
    apply_fn: UpdateApplyFn | None = None,
    process_manager_factory: ProcessManagerFactory | None = None,
) -> str | None:
    """在命中 ``RESTART_REQUIRED (10)`` 免费重拉前衔接无头更新应用。"""
    if mode is not UpdateMode.AUTO_APPLY:
        return None
    env = build_update_env(
        mirror_chyan_cdk=mirror_chyan_cdk,
        github_pat=github_pat,
        proxy_url=proxy_url,
    )
    applier = apply_fn or apply_update
    try:
        result = await applier(
            exe_path=exe_path,
            source=source,
            channel=channel,
            env=env,
            process_manager_factory=process_manager_factory,
        )
    except SessionError as exc:
        return f"重启前尝试 --apply-update 未完成，继续免费重拉 1 次：{exc}"
    if result.status is UpdateApplyStatus.UPDATED:
        return (
            f"重启前已通过 --apply-update 更新至 {result.current_version}，准备重拉"
        )
    return f"重启前检查已无待安装更新（{result.current_version}），准备重拉"
