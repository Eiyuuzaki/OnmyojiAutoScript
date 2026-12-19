# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
#
import re
from pathlib import Path
from PySide6.QtCore import QObject, Slot, Signal

from module.logger import logger

# 震惊到我姥姥家 除了第一个函数all_script_files是我自己写的
# 后面的都是github copilot写的
class Add(QObject):
    
    def __init__(self) -> None:
        super(Add, self).__init__()


    def _json_file_names(self, include_template: bool) -> list:
        """
        获取排序后的配置名，包含模板时将模板置于首位
        """
        config_path = Path.cwd() / 'config'
        names = [
            path.stem for path in config_path.glob('*.json')
            if include_template or path.stem != 'template'
        ]
        return sorted(names, key=lambda name: (name != 'template', name))

    @Slot(result="QVariantList")
    def all_script_files(self) -> list:
        """
        获取除模板外的所有脚本文件
        :return: ['oas1', 'oas2']
        """
        return self._json_file_names(include_template=False)

    @Slot(result="QVariantList")
    def all_json_file(self) -> list:
        """
        获取所有的json文件，模板置于首位
        :return: ['template', 'oas1', 'oas2']
        """
        return self._json_file_names(include_template=True)


    @Slot(str, str)
    def copy(self, file: str, template: str = 'template') -> None:
        """
        复制一个配置文件
        :param file:  不带json后缀
        :param template:
        :return:
        """
        # 与服务端共用配置名校验，防止 ../ 等越界写
        from module.server.config_manager import ConfigManager
        try:
            file_path = ConfigManager._config_file_path(file)
            template_path = ConfigManager._config_file_path(template)
        except Exception:
            logger.exception(f'Invalid config name: {file}')
            return
        with open(template_path, 'r', encoding='utf-8') as f:
            template_content = f.read()
        try:
            # 独占创建，避免检查后被并发创建覆盖
            f = open(file_path, 'x', encoding='utf-8')
        except FileExistsError:
            logger.error(f'{file_path} is exists')
            return
        with f:
            f.write(template_content)
        logger.info(f'copy {template_path} to {file_path}')


    @Slot(result="QString")
    def generate_script_name(self) -> str:
        """
        生成一个新的配置的名字
        :return:
        """
        all_script_files = self.all_script_files()
        if not all_script_files:
            return 'oas1'

        script_numbers = []
        for script_file in all_script_files:
            match = re.search(r'\d+', script_file)
            if match:
                script_number = int(match.group())
                script_numbers.append(script_number)

        if not script_numbers:
            return 'oas1'
        script_numbers.sort()
        new_script_number = script_numbers[-1] + 1
        return f'oas{new_script_number}'

if __name__ == "__main__":
    a = Add()
    print(a.all_script_files())
    print(a.all_json_file())
    print(a.generate_script_name())


