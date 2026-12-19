# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import json
from pathlib import Path
from PySide6.QtCore import QObject, Slot, Signal

from module.config.atomicwrites import atomic_write
from module.logger import logger

class Setting(QObject):

    @classmethod
    def copy_from_template(cls) -> bool:
        """
        从模板复制一个配置文件，失败时返回 False
        :return:
        """
        template_path = Path.cwd() / 'module' / 'config' / 'argument' / 'setting-template.json'
        setting_path = Path.cwd() / 'module' / 'config' / 'argument' / 'setting.json'
        try:
            with open(template_path, 'r', encoding='utf-8') as f:
                data = f.read()
            setting_path.parent.mkdir(parents=True, exist_ok=True)
            with atomic_write(setting_path, overwrite=True, encoding='utf-8') as f:
                f.write(data)
        except (OSError, UnicodeError):
            logger.exception('setting.json copy from template.json failed')
            return False
        logger.info('setting.json copy from template.json success')
        return True

    @Slot(result="QString")
    def read(self) -> str:
        """
        读取配置文件的数据，失败时返回空字符串
        :return:
        """
        setting_path = Path.cwd() / 'module' / 'config' / 'argument' / 'setting.json'
        try:
            if not setting_path.exists() and not self.copy_from_template():
                return ""
            with open(setting_path, 'r', encoding='utf-8') as f:
                return f.read()
        except (OSError, UnicodeError):
            logger.exception('setting.json read failed')
            return ""

    @Slot(str)
    def update(self, data: str) -> None:
        """
        更新配置文件的数据，先校验 JSON 对象再原子写入
        :return:
        """
        try:
            value = json.loads(data)
        except (TypeError, ValueError):
            logger.exception('setting.json contains invalid JSON')
            return
        if not isinstance(value, dict):
            logger.error('setting.json must contain a JSON object')
            return

        setting_path = Path.cwd() / 'module' / 'config' / 'argument' / 'setting.json'
        try:
            setting_path.parent.mkdir(parents=True, exist_ok=True)
            with atomic_write(setting_path, overwrite=True, encoding='utf-8') as f:
                f.write(data)
        except (OSError, UnicodeError):
            logger.exception('setting.json update failed')
            return
        logger.info('setting.json update success')
