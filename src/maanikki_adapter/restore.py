"""L2：MaaNikki 托管级原生配置恢复池（原子写盘、严格 JSON 校验、禁碰私有账本）。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from auto_mas_core import Config, ConfigRestorePool, RestoreContext
from auto_mas_core.host.utils_common_config import archive
from auto_mas_core.utils import get_logger

from .contract import LOGGER_NAME, ContractError, parse_strict_json

logger = get_logger(LOGGER_NAME)

_BACKUP_SUBDIR = "native_backups"
_INVALID_PROJECT_CHARS = ("/", "\\", ".", ":")


def _sanitize_project_name(name: str) -> str:
    return "".join("_" if ch in _INVALID_PROJECT_CHARS else ch for ch in name)


def _read_strict_json_object(path: Path) -> dict[str, object]:
    """严格读取 JSON 对象文件；损坏或非对象一律响亮抛错，严禁 ``or {}``。"""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ValueError(f"读取配置文件失败 {path}: {exc}") from exc
    try:
        parsed = parse_strict_json(raw, source=str(path))
    except ContractError as exc:
        raise ValueError(str(exc)) from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"配置文件顶层必须是 JSON 对象: {path}")
    return parsed


def _strip_jsonc_comments(content: str) -> str:
    """移除 ``interface.json`` 中可能存在的 JSONC 注释，保留字符串字面量原貌。"""
    out: list[str] = []
    idx = 0
    length = len(content)
    in_string = False
    while idx < length:
        ch = content[idx]
        if in_string:
            out.append(ch)
            if ch == "\\" and idx + 1 < length:
                out.append(content[idx + 1])
                idx += 2
                continue
            if ch == '"':
                in_string = False
            idx += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            idx += 1
            continue
        if ch == "/" and idx + 1 < length and content[idx + 1] == "/":
            idx += 2
            while idx < length and content[idx] not in ("\n", "\r"):
                idx += 1
            continue
        if ch == "/" and idx + 1 < length and content[idx + 1] == "*":
            end = content.find("*/", idx + 2)
            if end == -1:
                raise ValueError("interface.json 含未闭合的块注释")
            idx = end + 2
            continue
        out.append(ch)
        idx += 1
    return "".join(out)


def resolve_native_config_path(*, install_dir: Path | str | None) -> Path | None:
    """解析 MaaNikki 公开主配置文件路径（仅 ``config/mxu-*.json``）。

    绝不接触 ``adventure_reports``、``accounts``、``task_statistics`` 等私有账本。

    Args:
        install_dir: MaaNikki 安装目录。

    Returns:
        目标 ``mxu-*.json`` 文件路径；安装目录未配置时返回 ``None``。

    Raises:
        ValueError: ``interface.json`` 存在但 JSON 损坏或结构非法。
    """
    if install_dir is None or not str(install_dir).strip():
        return None
    root = Path(install_dir)
    interface_path = root / "interface.json"
    project_name: str | None = None
    if interface_path.is_file():
        try:
            raw_text = interface_path.read_text(encoding="utf-8")
            parsed = parse_strict_json(
                _strip_jsonc_comments(raw_text),
                source=str(interface_path),
            )
        except (OSError, UnicodeDecodeError, ContractError) as exc:
            raise ValueError(f"解析 interface.json 失败: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ValueError(f"interface.json 顶层必须是 JSON 对象: {interface_path}")
        raw_name = parsed.get("name")
        if raw_name is not None:
            if not isinstance(raw_name, str):
                raise ValueError(f"interface.json.name 必须是字符串: {interface_path}")
            project_name = raw_name.strip() or None

    filename = (
        f"mxu-{_sanitize_project_name(project_name)}.json"
        if project_name
        else "mxu.json"
    )
    if sys.platform == "darwin":
        data_root = Path.home() / "Library" / "Application Support" / "MXU"
    else:
        data_root = root
    return data_root / "config" / filename


def atomic_write_bytes(*, target: Path, content: bytes) -> None:
    """以 ``.tmp -> flush -> fsync -> os.replace`` 原子写入文件。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f"{target.name}.tmp")
    try:
        with tmp_path.open("wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError as cleanup_exc:
            logger.warning(f"清理临时文件失败 {tmp_path}: {cleanup_exc}")
        raise


def _resolve_install_dir(ctx: RestoreContext) -> Path | None:
    info = getattr(ctx.script_config, "info", None)
    raw = getattr(info, "install_dir", None) if info is not None else None
    if raw is None or not str(raw).strip():
        return None
    return Path(raw)


def _resolve_data_root(ctx: RestoreContext) -> Path:
    data_path = getattr(ctx.config, "data_path", None) if ctx.config is not None else None
    if data_path is not None:
        return Path(data_path)
    return Path(Config.data_path)


async def _native_backup_root(ctx: RestoreContext) -> Path | None:
    install_dir = _resolve_install_dir(ctx)
    if install_dir is None:
        return None
    return _resolve_data_root(ctx) / str(ctx.script_id) / _BACKUP_SUBDIR


async def _native_files(ctx: RestoreContext) -> dict[str, Path] | None:
    config_path = resolve_native_config_path(install_dir=_resolve_install_dir(ctx))
    if config_path is None or not config_path.is_file():
        return None
    _read_strict_json_object(config_path)
    return {config_path.name: config_path}


async def _preview_native(ctx: RestoreContext, ts: str) -> dict[str, object]:
    root = await _native_backup_root(ctx)
    if root is None:
        raise ValueError("未配置 MaaNikki 安装目录，无法预览备份")
    backup_dir = archive.get_backup_dir(root, ts)
    if backup_dir is None:
        raise ValueError(f"备份不存在: {ts}")
    candidates = [
        (rel, path)
        for rel, path in sorted(archive.dir_files(backup_dir).items())
        if rel not in archive.META_FILE_NAMES
        and path.name.startswith("mxu")
        and path.suffix.lower() == ".json"
    ]
    if not candidates:
        raise ValueError(f"备份中未找到 MaaNikki 配置文件: {ts}")
    rel_name, json_path = candidates[0]
    parsed = _read_strict_json_object(json_path)
    instances = parsed.get("instances")
    if instances is not None and not isinstance(instances, list):
        raise ValueError(f"备份配置 instances 字段必须是数组: {json_path}")
    instance_names = _extract_preview_instance_names(instances, source=json_path)
    version = parsed.get("version")
    return {
        "config_file": rel_name,
        "version": version if isinstance(version, str) else None,
        "instance_count": len(instances) if isinstance(instances, list) else 0,
        "instance_names": instance_names,
    }


def _extract_preview_instance_names(
    instances: list[object] | None, *, source: Path
) -> list[str]:
    """从公开 ``mxu-*.json`` 的 ``instances`` 数组提取实例名称列表。"""
    if instances is None:
        return []
    names: list[str] = []
    for idx, item in enumerate(instances):
        if not isinstance(item, dict):
            raise ValueError(f"备份配置 instances[{idx}] 必须是对象: {source}")
        raw_name = item.get("name")
        if raw_name is not None and not isinstance(raw_name, str):
            raise ValueError(f"备份配置 instances[{idx}].name 必须是字符串: {source}")
        if isinstance(raw_name, str) and raw_name.strip():
            names.append(raw_name.strip())
            continue
        raw_id = item.get("id")
        if raw_id is not None and not isinstance(raw_id, str):
            raise ValueError(f"备份配置 instances[{idx}].id 必须是字符串: {source}")
        if isinstance(raw_id, str) and raw_id.strip():
            names.append(raw_id.strip())
    return names


async def _restore_native(ctx: RestoreContext, ts: str) -> None:
    config_path = resolve_native_config_path(install_dir=_resolve_install_dir(ctx))
    if config_path is None:
        raise ValueError("未配置 MaaNikki 安装目录，无法恢复配置")
    root = await _native_backup_root(ctx)
    if root is None:
        raise ValueError("无法解析 MaaNikki 备份目录")
    backup_dir = archive.get_backup_dir(root, ts)
    if backup_dir is None:
        raise ValueError(f"备份不存在: {ts}")
    backup_file = backup_dir / config_path.name
    if not backup_file.is_file():
        raise ValueError(f"备份缺少配置文件 {config_path.name}: {ts}")
    _read_strict_json_object(backup_file)
    raw_content = backup_file.read_bytes()

    if config_path.is_file():
        archive.archive_files(
            {config_path.name: config_path},
            root,
            force=True,
        )
    atomic_write_bytes(target=config_path, content=raw_content)
    logger.info(f"已原子恢复 MaaNikki 原生配置: {config_path} <- {ts}")


NATIVE_RESTORE_POOL = ConfigRestorePool(
    key="native",
    kind="script",
    editor_scope="script",
    editor_events=("enter", "save"),
    files=_native_files,
    backup_root=_native_backup_root,
    preview=_preview_native,
    restore=_restore_native,
)

RESTORE_POOLS: tuple[ConfigRestorePool, ...] = (NATIVE_RESTORE_POOL,)
