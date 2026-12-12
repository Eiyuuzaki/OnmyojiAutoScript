import re

from PySide6.QtCore import QObject, Slot

from module.base.path_safety import config_files
from module.server.config_manager import ConfigManager


class Add(QObject):
    @Slot(result="QVariantList")
    def all_script_files(self) -> list:
        return [path.stem for path in config_files() if path.stem.casefold() != 'template']

    @Slot(result="QVariantList")
    def all_json_file(self) -> list:
        return ConfigManager.all_json_file()

    @Slot(str, str)
    def copy(self, file: str, template: str = 'template') -> None:
        ConfigManager.copy(file, template)

    @Slot(result="QString")
    def generate_script_name(self) -> str:
        numbers = [int(match.group()) for name in self.all_script_files()
                   if (match := re.search(r'\d+', name))]
        return f'oas{max(numbers, default=0) + 1}'
