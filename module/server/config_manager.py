import re
from pathlib import Path

from module.base.path_safety import config_files, safe_config_file_path
from module.config.atomicwrites import atomic_write
from module.logger import logger


class ConfigManager:
    @staticmethod
    def all_script_files() -> list[str]:
        names = sorted(path.stem for path in config_files() if path.stem.casefold() != 'template')
        if not names:
            ConfigManager.copy(file='oas1', template='template')
            names.append('oas1')
        return names

    @staticmethod
    def all_json_file() -> list[str]:
        return sorted((path.stem for path in config_files()),
                      key=lambda name: (name.casefold() != 'template', name))

    @staticmethod
    def _config_file_path(name: str) -> Path:
        # 配置名只能是单个文件名，同时拒绝跨平台路径分隔符和盘符
        if (
            not isinstance(name, str)
            or not name
            or name in {'.', '..'}
            or any(char in name for char in ('/', '\\', ':', '\x00'))
            or Path(name).name != name
        ):
            raise ValueError('配置名必须为不带路径的文件名')

        config_path = (Path.cwd() / 'config').resolve()
        file_path = (config_path / f'{name}.json').resolve()
        # resolve 同时防止现有符号链接指向配置目录外
        if file_path.parent != config_path:
            raise ValueError('配置文件必须位于 config 目录内')
        return file_path

    @staticmethod
    def copy(file: str, template: str = 'template') -> None:
        source = safe_config_file_path(template)
        target = safe_config_file_path(file, allow_template=False)
        if target.exists():
            logger.error(f'{target} already exists')
            return
        with source.open('r', encoding='utf-8') as src:
            with atomic_write(target, overwrite=False, encoding='utf-8') as dst:
                dst.write(src.read())
        logger.info(f'copy {source} to {target}')

    @staticmethod
    def generate_script_name() -> str:
        numbers = [int(match.group()) for name in ConfigManager.all_script_files()
                   if (match := re.search(r'\d+', name))]
        return f'oas{max(numbers, default=0) + 1}'

    @staticmethod
    def rename(old_name: str, new_name: str) -> bool:
        old_path = safe_config_file_path(old_name, allow_template=False)
        new_path = safe_config_file_path(new_name, allow_template=False)
        if not old_path.is_file() or new_path.exists():
            return False
        try:
            old_path.rename(new_path)
            logger.info(f'rename {old_path} to {new_path}')
            return True
        except OSError as e:
            logger.error(f'rename {old_path} to {new_path} failed: {e}')
            return False

    @staticmethod
    def delete(file: str) -> bool:
        path = safe_config_file_path(file, allow_template=False)
        if not path.is_file():
            return False
        try:
            path.unlink()
            logger.info(f'delete {path}')
            return True
        except OSError as e:
            logger.error(f'delete {path} failed: {e}')
            return False
