"""配置和资源只能使用经过校验的单段名称，不能通过文件系统别名切换目标。"""
from __future__ import annotations

import os
import stat
from pathlib import Path
from unicodedata import category


class PathSafetyError(ValueError):
    pass


_RESERVED_DEVICES = {'con', 'prn', 'aux', 'nul', 'conin$', 'conout$'} | {
    f'{kind}{index}' for kind in ('com', 'lpt') for index in '123456789¹²³'
}


def validate_component(value: str, *, field: str = 'name') -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise PathSafetyError(f'{field} 不能为空或包含首尾空白')
    if '..' in value or value.endswith('.') or any(c in '<>:"/\\|?*' for c in value):
        raise PathSafetyError(f'{field} 包含非法路径字符')
    if any(category(c) in {'Cc', 'Cs'} for c in value) or len(value.encode('utf-8')) > 255:
        raise PathSafetyError(f'{field} 含控制字符或长度超限')
    if value.partition('.')[0].rstrip().casefold() in _RESERVED_DEVICES:
        raise PathSafetyError(f'{field} 不能使用 Windows 保留设备名')
    return value


def _reject_alias(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise PathSafetyError('无法检查路径') from exc
    if (stat.S_ISLNK(info.st_mode) or
            getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT or
            (stat.S_ISREG(info.st_mode) and info.st_nlink > 1)):
        raise PathSafetyError('不允许文件链接或重解析点')


def _comparison_path(path: Path) -> Path:
    # Windows 在原子替换期间可能只为一侧保留扩展路径前缀；只折叠盘符及 UNC，不改实际 I/O 路径。
    if os.name != 'nt' or not path.drive.startswith('\\\\?\\'):
        return path
    text = str(path)
    if text[:8].upper() == '\\\\?\\UNC\\':
        return Path('\\\\' + text[8:])
    if text[4:5].isascii() and text[4:5].isalpha() and text[5:7] == ':\\':
        return Path(text[4:])
    return path


def safe_child_path(root: Path, *components: str) -> Path:
    if not components:
        raise PathSafetyError('缺少子路径')
    base = Path(root).absolute()
    _reject_alias(base)
    base = base.resolve()
    candidate = base
    for component in components:
        candidate /= validate_component(component, field='路径片段')
        _reject_alias(candidate)
    try:
        resolved = _comparison_path(candidate.resolve(strict=False))
        relative = resolved.relative_to(_comparison_path(base))
    except (OSError, RuntimeError, ValueError) as exc:
        raise PathSafetyError('路径不在指定目录内') from exc
    if relative.parts != candidate.relative_to(base).parts:
        raise PathSafetyError('不允许使用路径别名')
    return candidate


def safe_config_file_path(name: str, *, root: Path | None = None,
                          allow_template: bool = True) -> Path:
    name = validate_component(name, field='配置名')
    if name.casefold() == 'auth' or (not allow_template and name.casefold() == 'template'):
        raise PathSafetyError('系统保留名称不能作为实例配置')
    folder = root if root is not None else Path.cwd() / 'config'
    path = safe_child_path(folder, f'{name}.json')
    auth = os.environ.get('OAS_AUTH_FILE')
    if auth and path == Path(auth).resolve():
        raise PathSafetyError('鉴权文件不是实例配置')
    if path.exists() and not path.is_file():
        raise PathSafetyError('配置目标不是普通文件')
    return path


def config_files(root: Path | None = None):
    folder = root if root is not None else Path.cwd() / 'config'
    _reject_alias(folder)
    for path in folder.glob('*.json'):
        try:
            checked = safe_config_file_path(path.stem, root=folder)
        except PathSafetyError:
            continue
        if checked.is_file():
            yield checked
