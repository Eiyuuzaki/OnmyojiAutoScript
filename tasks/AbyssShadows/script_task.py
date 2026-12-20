# This Python file uses the following encoding: utf-8
# @brief    Ryou Dokan Toppa (阴阳竂道馆突破功能)
# @author   jackyhwei
# @note     draft version without full test
# github    https://github.com/roarhill/oas

from datetime import datetime
import time
from enum import Enum
from cached_property import cached_property
from time import sleep

from tasks.Component.SwitchSoul.switch_soul import SwitchSoul
from tasks.Component.GeneralBattle.general_battle import GeneralBattle
from tasks.GameUi.game_ui import GameUi
from tasks.GameUi.page import page_main, page_shikigami_records, page_guild

from module.logger import logger
from module.exception import TaskEnd
from module.base.timer import Timer
from module.exception import GamePageUnknownError, GameStuckError
from pathlib import Path
from tasks.AbyssShadows.config import AbyssShadows
from tasks.AbyssShadows.assets import AbyssShadowsAssets

class AreaType:
    """ 暗域类型 """
    DRAGON = AbyssShadowsAssets.I_ABYSS_DRAGON  # 神龙暗域
    PEACOCK = AbyssShadowsAssets.I_ABYSS_PEACOCK  # 孔雀暗域
    FOX = AbyssShadowsAssets.I_ABYSS_FOX  # 白藏主暗域
    LEOPARD = AbyssShadowsAssets.I_ABYSS_LEOPARD # 黑豹暗域

    @cached_property
    def name(self) -> str:
        """

        :return:
        """
        return Path(self.file).stem.upper()

    def __str__(self):
        return self.name

    __repr__ = __str__

class EnemyType(Enum):

    """ 敌人类型 """
    BOSS = 1  #  首领
    GENERAL = 2  #  副将
    ELITE = 3  #  精英


class ClickArea:
    """ 点击区域 """
    GENERAL_1 = AbyssShadowsAssets.C_GENERAL_1_CLICK_AREA
    GENERAL_2 = AbyssShadowsAssets.C_GENERAL_2_CLICK_AREA
    ELITE_1 = AbyssShadowsAssets.C_ELITE_1_CLICK_AREA
    ELITE_2 = AbyssShadowsAssets.C_ELITE_2_CLICK_AREA
    ELITE_3 = AbyssShadowsAssets.C_ELITE_3_CLICK_AREA
    BOSS= AbyssShadowsAssets.C_BOSS_CLICK_AREA

    @cached_property
    def name(self) -> str:
        """

        :return:
        """
        return Path(self.file).stem.upper()

    def __str__(self):
        return self.name

    __repr__ = __str__


def _select_boss_should_click(
    click_times, first_click_at, last_click_at, now,
    max_clicks=6, min_click_interval=5.0
):
    """select_boss 点击节流：30 秒容忍窗内最多点击 6 次、间隔至少 5 秒。

    放弃判定在循环内点击前评估（前置），满 30 秒不再补点第 7 次；
    零耗时时序下恰 6 次，真实点击带耗时时可能在第 6 次前因跨度达标
    放弃（5-6 次）。避免同坐标高频点击误触界面元素；界面真无响应时
    30 秒到点放弃。
    """
    if click_times >= max_clicks:
        return False
    if (last_click_at is not None
            and now - last_click_at < min_click_interval):
        return False
    return True


def _select_boss_should_give_up(
    click_times, first_click_at, now, min_clicks=3, min_span_seconds=30.0
):
    """select_boss 放弃条件：点击次数达标且距首次点击已满最小间隔。

    只数次数会让三次点击在数秒内打完、120 秒容忍窗形同虚设；要求
    时间跨度后，界面迟迟不响应才放弃，偶发慢响应有机会恢复。
    """
    return (
        click_times >= min_clicks
        and first_click_at is not None
        and now - first_click_at >= min_span_seconds
    )


class ScriptTask(GeneralBattle, GameUi, SwitchSoul, AbyssShadowsAssets):
    

    boss_fight_count = 0  # 首领战斗次数
    general_fight_count = 0  # 副将战斗次数
    elite_fight_count = 0  # 精英战斗次数
    
    def run(self):
        """ 狭间暗域主函数

        :return:
        """
        cfg: AbyssShadows = self.config.abyss_shadows

        # Reset counters explicitly: they are class attributes, so a
        # reused instance would otherwise inherit the previous run's counts.
        self.boss_fight_count = 0
        self.general_fight_count = 0
        self.elite_fight_count = 0
        self.battle_failed = False

        today = datetime.now().weekday()
        if today not in [4, 5, 6]:
            logger.info(f"Today is not abyss shadows day, exit")
            # 设置下次运行时间为本周五
            self.custom_next_run(task='AbyssShadows', custom_time=cfg.abyss_shadows_time.custom_run_time_friday, time_delta=4-today)
            raise TaskEnd
        if cfg.switch_soul_config.enable:
            self.goto_page(page_shikigami_records)
            self.run_switch_soul(cfg.switch_soul_config.switch_group_team)
        if cfg.switch_soul_config.enable_switch_by_name:
            self.goto_page(page_shikigami_records)
            self.run_switch_soul_by_name(cfg.switch_soul_config.group_name, cfg.switch_soul_config.team_name)
        success = True
        # 进入狭间
        self.goto_abyss_shadows()
        # 第一次默认选择神龙暗域
        if not self.select_boss(AreaType.DRAGON):
            logger.warning("Failed to enter abyss shadows")
            self.goto_main()
            self.set_next_run(task='AbyssShadows', finish=False, server=True, success=False)
            raise TaskEnd(success=False)
        
        # 等待可进攻时间  
        self.device.stuck_record_add('BATTLE_STATUS_S')
        # 集结中图片
        self.wait_until_disappear(self.I_WAIT_TO_START)
        self.device.stuck_record_clear()

        # 未开启智能伤害准备攻打精英、副将、首领
        if not cfg.abyss_shadows_combat_time.CombatTime_enable:
            while 1:
                # 点击战报按钮
                find_list = [EnemyType.BOSS, EnemyType.GENERAL, EnemyType.ELITE]
                for enemy_type in find_list:
                    # 寻找敌人并开始战斗,
                    if not self.find_enemy(enemy_type):
                        logger.warning(f"Failed to find {enemy_type.name} enemy, exit")
                        break
                if self.battle_failed:
                    success = False
                    break
                logger.info(f"Current fight times: boss {self.boss_fight_count} times, general {self.general_fight_count}  times, elite {self.elite_fight_count} times")
                # 正常应该打完一个区域了，检查攻打次数，如没打够则切换到下一个区域，默认神龙 -> 孔雀 -> 白藏主 -> 黑豹
                if self.boss_fight_count >= 2 and self.general_fight_count >= 4 and self.elite_fight_count >= 6:
                    success = True
                    break
                else:
                    #切换区域之前关闭战报
                    self.appear_then_click(self.I_ABYSS_MAP_EXIT, interval=1)
                    current_area = self.check_current_area()
                    logger.info(f"Current area is {current_area}, switch to next area")
                    if current_area == AreaType.DRAGON:
                        if not self.change_area(AreaType.PEACOCK):
                            success = False
                            break
                        continue
                    elif current_area == AreaType.PEACOCK:
                        if not self.change_area(AreaType.FOX):
                            success = False
                            break
                        continue
                    elif current_area == AreaType.FOX:
                        if not self.change_area(AreaType.LEOPARD):
                            success = False
                            break
                        continue
                    else:
                        logger.warning("All enemy types have been defeated, but not enough enemy to fight, exit")
                        break

        # 开启智能伤害
        if cfg.abyss_shadows_combat_time.CombatTime_enable:
            while True:
                # 1. 先攻打 1 个 BOSS
                if self.boss_fight_count < 2:
                    self.boss_fight_count = self.fight_and_switch(EnemyType.BOSS, 2, self.boss_fight_count,
                                                             lambda: self.switch_area())
                    if self.battle_failed:
                        success = False
                        break

                # 2. 攻打 2 个 GENERAL
                if self.general_fight_count < 4:
                    self.general_fight_count = self.fight_and_switch(EnemyType.GENERAL, 4, self.general_fight_count,
                                                                lambda: self.switch_area())
                    if self.battle_failed:
                        success = False
                        break

                # 3. 攻打 3 个 ELITE
                if self.elite_fight_count < 6:
                    self.elite_fight_count = self.fight_and_switch(EnemyType.ELITE, 6, self.elite_fight_count,
                                                              lambda: self.switch_area())
                    if self.battle_failed:
                        success = False
                        break

                # 检查是否已完成所有任务
                logger.info(f"Current fight times: boss {self.boss_fight_count} times, general {self.general_fight_count} times, elite {self.elite_fight_count} times")
                if self.boss_fight_count >= 2 and self.general_fight_count >= 4 and self.elite_fight_count >= 6:
                    logger.info("All fights completed")
                    success = True
                    break
                else:
                    #没打满我也没办法就最后一张图，看看有没有剩余的吧没有也不想跑了
                    find_list = [EnemyType.BOSS, EnemyType.GENERAL, EnemyType.ELITE]
                    for enemy_type in find_list:
                        # 寻找敌人并开始战斗,
                        if not self.find_enemy(enemy_type):
                            logger.warning(f"Failed to find {enemy_type.name} enemy, exit")
                            break
                    logger.info(f"Current fight times: boss {self.boss_fight_count} times, general {self.general_fight_count}  times, elite {self.elite_fight_count} times")
                    logger.warning("All enemy types have been defeated, but not enough enemy to fight, exit")
                    # 兜底战斗失败时不得按成功收尾
                    success = not self.battle_failed
                    break

        # 保持好习惯，一个任务结束了就返回到庭院，方便下一任务的开始
        self.goto_main()

        # 设置下次运行时间
        if success:
            logger.info("Reschedule next abyss shadows run")
            if today == 4:
                # 周五推迟到周六
                logger.info(f"The next abyss shadows day is Saturday")
                self.custom_next_run(task='AbyssShadows', custom_time=cfg.abyss_shadows_time.custom_run_time_saturday, time_delta=1)
            elif today == 5:
                # 周六推迟到周日
                logger.info(f"The next abyss shadows day is Sunday")
                self.custom_next_run(task='AbyssShadows', custom_time=cfg.abyss_shadows_time.custom_run_time_sunday, time_delta=1)
            elif today == 6:
                # 周日推迟到下周五
                logger.info(f"The next abyss shadows day is Friday")
                self.custom_next_run(task='AbyssShadows', custom_time=cfg.abyss_shadows_time.custom_run_time_friday, time_delta=5)
        else:
            self.set_next_run(task='AbyssShadows', finish=True, server=True, success=False)
        raise TaskEnd(success=success)



    #攻击并进行区域切换
    def fight_and_switch(self, enemy_type, required_count, fight_count, next_area_func):
        if enemy_type == EnemyType.BOSS:
            count_attr = "boss_fight_count"
        elif enemy_type == EnemyType.GENERAL:
            count_attr = "general_fight_count"
        else:
            count_attr = "elite_fight_count"
        iterations = 0
        fight_timer = Timer(1800).start()
        while fight_count < required_count: # 0-2
            iterations += 1
            if iterations > 30 or fight_timer.reached():
                logger.warning(
                    f"fight_and_switch {enemy_type.name} exceeded limits "
                    f"(iterations={iterations}), stop")
                self.battle_failed = True
                return getattr(self, count_attr)
            before = getattr(self, count_attr)
            if not self.find_enemy(enemy_type):
                logger.warning(f"Failed to find {enemy_type.name} enemy, exit")
                if self.battle_failed:
                    return getattr(self, count_attr)
                current_area = self.check_current_area()
                if current_area == AreaType.LEOPARD:
                    return getattr(self, count_attr)
                if not next_area_func():
                    return getattr(self, count_attr)
                continue
            fight_count = getattr(self, count_attr)
            logger.info(
                f"Current fight times: boss {self.boss_fight_count} times, general {self.general_fight_count} times, elite {self.elite_fight_count} times")

            # 完成攻打后切换区域
            current_area = self.check_current_area()
            if fight_count == before:
                if current_area == AreaType.LEOPARD:
                    return fight_count
                if not next_area_func():
                    return fight_count
            elif fight_count < required_count and current_area != AreaType.LEOPARD:
                if not next_area_func():
                    return fight_count
        return fight_count

    def switch_area(self):
        #确保没有战报页面
        self.appear_then_click(self.I_ABYSS_MAP_EXIT, interval=1)
        current_area = self.check_current_area()
        logger.info(f"Current area is {current_area}, switch to next area")
        if current_area == AreaType.DRAGON:
            if self.change_area(AreaType.PEACOCK):
                return True
        elif current_area == AreaType.PEACOCK:
            if self.change_area(AreaType.FOX):
                return True
        elif current_area == AreaType.FOX:
            if self.change_area(AreaType.LEOPARD):
                return True
        else:
            logger.warning("All areas have been completed, exit")
            return False
        self.battle_failed = True
        return False



    def check_current_area(self, wait_time: float = 30, raise_on_timeout: bool = True) -> AreaType | None:
        ''' 获取当前区域
        :param wait_time: 最长等待秒数，超时后按 raise_on_timeout 决定抛错或返回 None
        :return AreaType
        '''
        timer = Timer(wait_time).start()
        while not timer.reached():
            self.screenshot()
            if self.appear(self.I_PEACOCK_AREA):
                return AreaType.PEACOCK
            elif self.appear(self.I_DRAGON_AREA):
                return AreaType.DRAGON
            elif self.appear(self.I_FOX_AREA):
                return AreaType.FOX
            elif self.appear(self.I_LEOPARD_AREA):
                return AreaType.LEOPARD
        if raise_on_timeout:
            raise GamePageUnknownError('AbyssShadows: no area marker appeared, current page unknown')
        return None

    def change_area(self, area_name: AreaType) -> bool:
        ''' 切换到下个区域
        :return
        '''
        timer = Timer(120).start()
        select_boss_failures = 0
        while not timer.reached():
            # 确保切换区域前不在战报页面
            if self.appear_then_click(self.I_ABYSS_MAP_EXIT, interval=1):
                continue
            self.screenshot()
            # 判断当前区域是否正确。区域选择界面可能不含区域标志，
            # 这里只做短等待，识别不到就继续走选区逻辑而不是卡死。
            current_area = self.check_current_area(wait_time=2, raise_on_timeout=False)
            if current_area == area_name:
                return True
            # 切换区域界面
            if self.appear(self.I_ABYSS_DRAGON):
                if self.select_boss(area_name):
                    select_boss_failures = 0
                    logger.info(f"Switch to {area_name.name}")
                else:
                    select_boss_failures += 1
                    logger.warning(
                        f"Select boss for {area_name.name} failed while switching area "
                        f"({select_boss_failures}/3)"
                    )
                    if select_boss_failures >= 3:
                        return False
                continue
            # 点击更换领域按钮
            if self.appear_then_click(self.I_CHANGE_AREA,interval=4):
                logger.info(f"Click {self.I_CHANGE_AREA.name}")
                continue

        logger.warning(f"Switch area to {area_name} timed out")
        return False
    
    def goto_main(self):
        ''' 保持好习惯，一个任务结束了就返回庭院，方便下一任务的开始或者是出错重启
        '''
        logger.info("Exiting abyss_shadows")
        self.goto_page(page_main)

    def goto_abyss_shadows(self) -> bool:
        ''' 进入狭间
        :return bool
        '''
        logger.info("Entering abyss_shadows")
        self.goto_page(page_guild)

        timer = Timer(300).start()
        while not timer.reached():
            self.screenshot()
            # Entering Shenshe can resume an active Abyss Shadows map directly.
            if self.appear(self.I_ABYSS_NAVIGATION):
                logger.info("Already in abyss_shadows")
                return True
            # 进入神社
            if self.appear_then_click(self.I_RYOU_SHENSHE,interval=1):
                logger.info("Enter Shenshe")
                continue
            # 查找狭间
            if not self.appear(self.I_ABYSS_SHADOWS, threshold=0.8):
                self.swipe(self.S_TO_ABBSY_SHADOWS,interval=3)
                continue
            # 进入狭间
            if self.appear_then_click(self.I_ABYSS_SHADOWS):
                logger.info("Enter abyss_shadows")
                return True
        raise GameStuckError('AbyssShadows: goto_abyss_shadows timeout')
 
    def select_boss(self, area_name: AreaType) -> bool:
        ''' 选择暗域类型
        :return 
        '''
        click_times = 0
        first_click_at = None
        last_click_at = None
        timer = Timer(120).start()
        while not timer.reached():
            self.screenshot()
            # 导航已出现直接成功，不再多点区域图
            if self.appear(self.I_ABYSS_NAVIGATION):
                return True
            # 区域图片与入口图片不一致，使用点击进去

            if self.appear(self.I_ABYSS_DRAGON):
                now = time.monotonic()
                # 放弃判定前置：跨度达标先放弃，不再补点下一次
                if _select_boss_should_give_up(
                    click_times, first_click_at, now
                ):
                    logger.info(f"select boss: {area_name.name} failed")
                    return False
                if not _select_boss_should_click(
                    click_times, first_click_at, last_click_at, now
                ):
                    # 节流等待中：不点击，但仍继续检测导航是否已出现
                    self.device.sleep(1)
                else:
                    is_click = False
                    match area_name:
                        case AreaType.DRAGON: is_click = self.click(self.C_ABYSS_DRAGON,interval=2)
                        case AreaType.PEACOCK: is_click = self.click(self.C_ABYSS_PEACOCK,interval=2)
                        case AreaType.FOX: is_click = self.click(self.C_ABYSS_FOX,interval=2)
                        case AreaType.LEOPARD: is_click = self.click(self.C_ABYSS_LEOPARD,interval=2)
                    if is_click:
                        click_times += 1
                        now = time.monotonic()
                        if first_click_at is None:
                            first_click_at = now
                        last_click_at = now
                        logger.info(f"Click {area_name.name} {click_times} times")
                        if _select_boss_should_give_up(
                            click_times, first_click_at, now
                        ):
                            logger.info(f"select boss: {area_name.name} failed")
                            return False
                    if click_times >= 3:
                        self.device.sleep(1)
        logger.warning(f"select boss: {area_name.name} timeout")
        return False

    def find_enemy(self, enemy_type: EnemyType) -> bool:
        ''' 寻找敌人,并开始寻路进入战斗
        :return 是否找到敌人，若目标已死亡则返回False，否则返回True
        True 找到敌人，并已经战斗完成
        '''
        logger.info(f"Find enemy: {enemy_type}")
        timer = Timer(120).start()
        while 1:
            if timer.reached():
                logger.warning("find_enemy timeout while waiting for abyss map")
                return False
            self.screenshot()
            # 点击战报按钮
            if self.appear(self.I_ABYSS_MAP):
                break
            if self.appear_then_click(self.I_ABYSS_NAVIGATION,interval=1):
                continue
 
        match enemy_type:
            case EnemyType.BOSS: success = self.run_boss_fight()
            case EnemyType.GENERAL: success = self.run_general_fight()
            case EnemyType.ELITE: success = self.run_elite_fight()
            
        return success    

    def run_boss_fight(self) -> bool:
        ''' 首领战斗
        只要进入了战斗都返回成功
        :return 
        '''
        if self.boss_fight_count >= 2:
            logger.info(f"boss fight count {self.boss_fight_count} times, skip")
            return True
        success = True
        logger.info(f"Run boss fight") 
        if self.click_enemy_area(ClickArea.BOSS):
            logger.info(f"Click {ClickArea.BOSS.name}")
            battle_ok = self.run_general_battle_back(Monster_type="BOSS")
            if battle_ok:
                self.boss_fight_count += 1
                logger.info(f'Fight, boss_fight_count {self.boss_fight_count} times')
                return True
            self.battle_failed = True
            logger.warning("Boss battle did not complete, not counting fight")
            return False
        else:
            success = False
        return success

    def run_general_fight(self) -> bool:
        ''' 副将战斗
        :return 
        '''
        general_list = [ClickArea.GENERAL_1, ClickArea.GENERAL_2]
        logger.info(f"Run general fight") 
        for general in general_list:
            # 副将战斗次数达到4个时，退出循环
            if self.general_fight_count >= 4:
                logger.info(f"general fight count {self.general_fight_count} times, skip")
                break
            if self.click_enemy_area(general):
                logger.info(f"Click {general.name}")
                battle_ok = self.run_general_battle_back(Monster_type="GENERAL")
                if battle_ok:
                    self.general_fight_count += 1
                    logger.info(f'Fight, general_fight_count {self.general_fight_count} times')
                else:
                    self.battle_failed = True
                    return False
        return True


    def run_elite_fight(self) -> bool:
        ''' 精英战斗
        :return 
        '''
        elite_list = [ClickArea.ELITE_1, ClickArea.ELITE_2, ClickArea.ELITE_3]
        logger.info(f"Run elite fight")  
        for elite in elite_list:
            # 精英战斗次数达到6个时，退出循环
            if self.elite_fight_count >= 6:
                logger.info(f"Elite fight count {self.elite_fight_count} times, skip")
                break
            if self.click_enemy_area(elite):
                logger.info(f"Click {elite.name}")
                battle_ok = self.run_general_battle_back(Monster_type="ELITE")
                if battle_ok:
                    self.elite_fight_count += 1
                    logger.info(f'Fight, elite_fight_count {self.elite_fight_count} times')
                else:
                    self.battle_failed = True
                    return False
        return True

    def click_enemy_area(self, click_area: ClickArea) -> bool:
        suceess = True
        ''' 点击敌人区域
        
        :return 
        '''
        logger.info(f"Click enemy area: {click_area.name}")
        # 点击战报
        timer = Timer(300).start()
        while 1:
            if timer.reached():
                logger.warning("click_enemy_area timeout while opening battle report")
                return False
            self.screenshot()
            if self.appear_then_click(self.I_ABYSS_NAVIGATION, interval=1.5):
                logger.info(f"Click {self.I_ABYSS_NAVIGATION.name}")
                continue
            if self.appear(self.I_ABYSS_MAP):
                logger.info("Find abyss map, exit")
            
            click_times = 0
            # 点击攻打区域
            while 1:
                if timer.reached():
                    logger.warning("click_enemy_area timeout while clicking enemy area")
                    return False
                self.screenshot()
                # 如果点3次还没进去就表示目标已死亡,跳过
                if click_times >= 3:
                    logger.warning(f"Failed to click {click_area}")
                    return False
                # 出现前往按钮就退出
                if self.appear(self.I_ABYSS_GOTO_ENEMY):
                    break
                if self.click(click_area,interval=1.5):
                    click_times += 1
                    continue
                if self.appear_then_click(self.I_ENSURE_BUTTON,interval=1):
                    continue
        
            # 点击前往按钮
            while 1:
                if timer.reached():
                    logger.warning("click_enemy_area timeout while clicking goto enemy")
                    return False
                self.screenshot()
                if self.appear_then_click(self.I_ABYSS_GOTO_ENEMY,interval=1):
                    logger.info(f"Click {self.I_ABYSS_GOTO_ENEMY.name}")
                    # 点击敌人后，如果是不同区域会确认框，点击确认                
                    if self.appear_then_click(self.I_ENSURE_BUTTON, interval=1):
                        logger.info(f"Click {self.I_ENSURE_BUTTON.name}")
                    # 跑动画比较花时间
                    sleep(3)
                    continue
                else:
                    break
            
            # 如果遇到点击前往按钮后不动的 bug，则再次尝试进入
            if self.wait_until_appear(self.I_ABYSS_FIRE, wait_time=20):
                break
            logger.warning("Failed to enter fire")
        
        # 点击战斗按钮
        timer = Timer(120).start()
        while 1:
            if timer.reached():
                logger.warning("click_enemy_area timeout while waiting for prepare highlight")
                return False
            self.screenshot()
            if self.appear_then_click(self.I_ABYSS_FIRE,interval=1):
                  
                logger.info(f"Click {self.I_ABYSS_FIRE.name}")        
                # 挑战敌人后，如果是奖励次数上限，会出现确认框   
                if self.appear_then_click(self.I_ENSURE_BUTTON, interval=1):
                    logger.info(f"Click {self.I_ENSURE_BUTTON.name}")
                continue
            if self.appear(self.I_PREPARE_HIGHLIGHT):
                break
            
        return suceess

    def run_general_battle_back(self, Monster_type: str) -> bool:
        """
        重写父类方法，因为狭间暗域的准备和战斗流程不一样
        进入挑战然后直接返回
        :param config:
        :return:
        """
        cfg: AbyssShadows = self.config.abyss_shadows
        # Only treat the prepare button's disappearance as "battle started"
        # after it has actually been seen; otherwise a loading screen or a
        # recognition miss would start the combat timer prematurely.
        equipping_seen = False
        prepare_timer = Timer(60).start()
        while not prepare_timer.reached():
            #确保进入战斗
            self.screenshot()
            if self.appear(self.I_EQUIPPING):
                equipping_seen = True
                self.click(self.I_EQUIPPING, interval=1.5)
            elif equipping_seen:
                break
        else:
            logger.warning("Prepare button never confirmed, battle did not start")
            return False
        logger.info(f"Click {self.I_EQUIPPING.name}")
        logger.info(f"点击准备了")

        # 进入战斗后，开始计时
        start_time = time.monotonic()
        if cfg.abyss_shadows_combat_time.CombatTime_enable:
            self.device.stuck_record_add('BATTLE_STATUS_S')
            if Monster_type == "BOSS":  # BOSS战斗
                combat_time = cfg.abyss_shadows_combat_time.boss_combat_time
            elif Monster_type == "GENERAL":  # 是副将战斗
                combat_time = cfg.abyss_shadows_combat_time.general_combat_time
            elif Monster_type == "ELITE":  #  精英战斗
                combat_time = cfg.abyss_shadows_combat_time.elite_combat_time
            else:
                combat_time = 60  # 默认为 60 秒
            if not 0 < combat_time <= 3600:
                logger.warning(f"Invalid combat_time {combat_time}, fall back to 60s")
                combat_time = 60
            # 等待设定的战斗时间
            while time.monotonic() - start_time < combat_time:
                self.screenshot()
                if self.appear_then_click(self.I_WIN, interval=1.5):
                    break
            logger.info("Combat time ended, proceeding to exit.")
            self.device.stuck_record_clear()
        # 点击胜利标志后不能直接返回：可能还有结算/奖励页面要处理，
        # 必须确认回到暗域导航页才算本场结束。
        exit_timer = Timer(120).start()
        while not exit_timer.reached():
            self.screenshot()
            if self.appear(self.I_ABYSS_NAVIGATION):
                logger.info("Back to abyss navigation page")
                return True
            if self.appear_then_click(self.I_EXIT, interval=2):
                continue
            if self.appear_then_click(self.I_UI_CONFIRM, interval=2):
                continue
            if self.appear_then_click(self.I_WIN, interval=2):
                continue
        logger.warning("Failed to return to abyss navigation page after battle")
        return False



if __name__ == "__main__":
    from module.config.config import Config
    from module.device.device import Device

    config = Config('zhu')
    device = Device(config)
    t = ScriptTask(config, device)
    t.run()
