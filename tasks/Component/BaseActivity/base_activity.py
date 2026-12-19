# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from tasks.Component.GeneralBattle.general_battle import GeneralBattle
from abc import ABC, abstractmethod

class BaseActivity(GeneralBattle, ABC):
    # ABC is required for @abstractmethod to actually block instantiation;
    # without ABCMeta in the MRO the decorator is a no-op.
    @abstractmethod
    def run(self) -> None:
        pass

    # home_main/main_home are intentionally NOT abstract: no subclass
    # implements them and nothing calls them, so making them abstract
    # would render every existing activity task non-instantiable.
    def home_main(self) -> bool:
        """
        从庭院到活动的爬塔界面
        :return:
        """
        raise NotImplementedError

    def main_home(self) -> bool:
        """
        从活动的爬塔界面到庭院
        :return:
        """
        raise NotImplementedError