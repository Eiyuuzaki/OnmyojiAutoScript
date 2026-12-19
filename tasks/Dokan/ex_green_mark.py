from enum import Enum

import cv2
import numpy as np

from module.atom.click import RuleClick
from module.base.timer import Timer
from module.logger import logger
from tasks.Component.GeneralBattle.config_general_battle import GreenMarkType
from tasks.Component.GeneralBattle.general_battle import GeneralBattle
from tasks.Dokan.utils import retry

# 绿标 HSV 阈值（只读常量，避免每次检测重复创建数组）
_GREEN_HSV_LOWER = np.array([67, 115, 110])
_GREEN_HSV_UPPER = np.array([80, 255, 232])
_GREEN_HSV_LOWER.setflags(write=False)
_GREEN_HSV_UPPER.setflags(write=False)


class GreenMarkState(int, Enum):
    #
    NOT_INIT = 0,
    INITED = 1,
    # 备用
    MARKED = 2,
    DISAPPEARED = 3


class ExtendGreenMark(GeneralBattle):
    # 绿标消失临界值
    MAX_DISAPPEAR_COUNT = 40
    MAX_DISAPPEAR_TIME = 4
    # 尝试生成绿标的间隔
    GREEN_MARK_INTERVAL = 1

    def __init__(self, config, device):
        super().__init__(config, device)
        self.super_green_mark = self.green_mark
        # 运行时状态一律实例属性：类属性 Timer 会被多实例共享，
        # 一个实例 start/reset/clear 会改变另一个实例的消失计时
        # 式神名称
        self._shikigami_name = ""
        # 绿标检测范围，x,y,w,h
        self._green_mark_detect_area: list[int] = None
        # 式神名称范围，OCR检测出的式神名位置，x,y,w,h
        self._green_mark_click_roi: list[int] = None
        # 绿标消失后，screenshot的次数
        self._disappear_count = 0
        # 绿标消失的时间
        self._disappear_timer = Timer(self.MAX_DISAPPEAR_TIME)
        # 判断是否开始检测绿标
        self._state = GreenMarkState.NOT_INIT

    def init_green_mark_from_cfg(self, names: str = None,
                                 green_mark_type: GreenMarkType = GreenMarkType.GREEN_MAIN):
        self._shikigami_name = names
        if self._shikigami_name is None or self._shikigami_name == "":
            # 使用默认的绿标模式
            tmp = self.generate_green_mark_area(green_mark_type)
            self._green_mark_click_roi = tmp.roi_front
        else:
            # 使用式神名称进行绿标
            def detect_name_position_retry():
                self.device.screenshot()
                return self.detect_name_position(self.device.image, self._shikigami_name)

            # 多试几次，避免识别失败
            self._green_mark_click_roi = retry(detect_name_position_retry, 3)

        #
        self._green_mark_detect_area = self.calc_green_mark_locate_area(self._green_mark_click_roi)
        self.start_green_mark()
        return


    def generate_green_mark_area(self, mark_mode: GreenMarkType = GreenMarkType.GREEN_MAIN):
        if mark_mode is None:
            mark_mode = GreenMarkType.GREEN_MAIN
        result = None
        logger.info(mark_mode.name)
        match mark_mode:
            case GreenMarkType.GREEN_LEFT1:
                result = self.C_GREEN_LEFT_1
                logger.info("Green left 1")
            case GreenMarkType.GREEN_LEFT2:
                result = self.C_GREEN_LEFT_2
                logger.info("Green left 2")
            case GreenMarkType.GREEN_LEFT3:
                result = self.C_GREEN_LEFT_3
                logger.info("Green left 3")
            case GreenMarkType.GREEN_LEFT4:
                result = self.C_GREEN_LEFT_4
                logger.info("Green left 4")
            case GreenMarkType.GREEN_LEFT5:
                result = self.C_GREEN_LEFT_5
                logger.info("Green left 5")
            case GreenMarkType.GREEN_MAIN:
                result = self.C_GREEN_MAIN
                logger.info("Green main")
        if result is None:
            logger.error(f'Unknown green mark mode {mark_mode}, fall back to GREEN_MAIN')
            result = self.C_GREEN_MAIN
        return result

    def ex_green_mark_3_retry(self, enable: bool = False,
                              mark_mode: GreenMarkType = GreenMarkType.GREEN_MAIN):
        """
        兼容入口：旧实现（带检测线程重试）已移除，这里只委托 GeneralBattle.green_mark。
        change_green_mark() 会把 obj.green_mark 替换为本方法，
        本方法经 __init__ 捕获的 super_green_mark 调用原实现，不会递归。
        """
        if not enable:
            return
        return self.super_green_mark(enable=enable, mark_mode=mark_mode)

    def detect_name_position(self, img, names: str) -> list[int]:
        def similarity(txt1, txt2):
            txtset1 = set(txt1)
            txtset2 = set(txt2)
            intersection = txtset1.intersection(txtset2)
            union = txtset1.union(txtset2)
            if not union:
                return 0.0
            return len(intersection) / len(union)

        if not names:
            return None
        name_list = [name for name in names.split(',') if name]
        if not name_list:
            return None
        # 此处为了获取到OCR模型，随机选择一个了RuleOcr对象，可以使用任意的RuleOcr对象
        # 同一截图对每个名字重复 OCR 没有意义，只识别一次（名字顺序仍为优先级）
        res_list = self.O_EXP_50.model.detect_and_ocr(img, 0.7)
        # 增加日志输出，方便纠错
        output = [item.ocr_text for item in res_list]
        logger.info(f"detect res_list:{output}")
        for name in name_list:
            candidates = [(similarity(item.ocr_text, name), item.score, item)
                          for item in res_list if item.ocr_text]
            candidates = [c for c in candidates if c[0] > 0.5]
            if not candidates:
                continue
            # 相似度优先、同相似度下选 OCR 置信度最高者（score 越高越好）
            best = max(candidates, key=lambda c: (c[0], c[1]))
            box = best[2].box
            logger.info(f"detect{best[2].ocr_text} with name:{name} in {box}")
            # 经实验，点击式神名称位置，可能点击不到，故此做一个修正
            offset = [5, 30, -10, 0]
            # x,y,w,h
            return [box[0, 0] + offset[0], box[0, 1] + offset[1], box[2, 0] - box[0, 0] + offset[2],
                    box[2, 1] - box[0, 1] + offset[3]]
        return None

    def calc_green_mark_locate_area(self, roi, margin=None):
        """
        @param roi: 根据名字OCR得出的ROI,格式为x,y,w,h
        @type roi: list[int]
        @param margin: 扩展大小，格式为top,right,bottom,left,同CSS margin
        @type margin:
        @return:
        @rtype:

        """
        if roi is None:
            return [0, 0, 1280, 720]
        if margin is None:
            margin = [160, 40, 20, 80]
        # 先把扩张后的区域与屏幕求交集再算宽高：
        # 旧写法只裁剪起点、宽高仍按未裁剪的 x/y 计算，靠左/上边缘时区域会越界
        x1 = min(1280, max(0, roi[0] - margin[3]))
        y1 = min(720, max(0, roi[1] - margin[0]))
        x2 = min(1280, max(0, roi[0] + roi[2] + margin[1]))
        y2 = min(720, max(0, roi[1] + roi[3] + margin[2]))
        return [x1, y1, max(0, x2 - x1), max(0, y2 - y1)]

    def detect_green_mark(self, img=None, area=None):
        # 确定本次检测的 roi（纯计算，不写共享规则）
        if area is not None:
            roi = area
        elif self._green_mark_detect_area is not None:
            roi = self._green_mark_detect_area
        else:
            roi = (0, 0, 1280, 720)

        if img is not None:
            self.device.image = img

        def detect_green_marker_base(image):
            hsv_image = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)
            mask = cv2.inRange(hsv_image, _GREEN_HSV_LOWER, _GREEN_HSV_UPPER)
            result = cv2.bitwise_and(image, image, mask=mask)
            # 伤害数字，御魂生效后弹出会遮挡绿标信息，目前的策略：尽量的延长检测到绿标的时间
            res = (self.I_GREEN_MARKER_LEFT_TOP.match(result)
                   or self.I_GREEN_MARKER_BOTTOM.match(result)
                   or self.I_GREEN_MARKER.match(result))
            return res

        # roi_back 是共享资产：临时赋值、检测后在 finally 还原，
        # 避免一次带 area 的调用污染后续所有绿标检测区域
        rules = (self.I_GREEN_MARKER, self.I_GREEN_MARKER_LEFT_TOP, self.I_GREEN_MARKER_BOTTOM)
        saved_roi_backs = [rule.roi_back for rule in rules]
        try:
            for rule in rules:
                rule.roi_back = list(roi)
            return bool(detect_green_marker_base(self.device.image))
        finally:
            for rule, saved in zip(rules, saved_roi_backs):
                rule.roi_back = saved

    def green_mark_screenshot(self, callback=None):
        """
            替代原有screenshot
        @return:
        @rtype:
        """
        self.screenshot()
        # 若未初始化，直接返回，不检测绿标状态
        if self._state == GreenMarkState.NOT_INIT or self._state is None:
            return self.device.image

        # 检测式神名区域
        if self._green_mark_click_roi is None and (self._shikigami_name is not None and self._shikigami_name != ""):
            self._green_mark_click_roi = self.detect_name_position(self.device.image, self._shikigami_name)
            if self._green_mark_click_roi is not None:
                self._green_mark_detect_area = self.calc_green_mark_locate_area(self._green_mark_click_roi)

        # 如果检测到绿标，直接返回
        if self.detect_green_mark(self.device.image):
            self._disappear_count = 0
            self._disappear_timer.reset()
            if self._state != GreenMarkState.MARKED:
                logger.info("green mark appear")
                self._state = GreenMarkState.MARKED
            return self.device.image

        if self._state != GreenMarkState.DISAPPEARED:
            logger.info("green mark DISappear")
            self._state = GreenMarkState.DISAPPEARED
        self._disappear_count += 1
        self._disappear_timer.start()
        if self.need_green_mark():
            if self.green_mark_with_area(interval=self.GREEN_MARK_INTERVAL):
                self._disappear_timer.reset()
                self._disappear_count = 0
                if callback is not None:
                    # 回调只是附加通知，其异常不应中断截图/绿标检测流程
                    try:
                        callback()
                    except Exception:
                        logger.exception('Green mark callback failed')
        return self.device.image

    def need_green_mark(self):
        result = self._disappear_count > self.MAX_DISAPPEAR_COUNT
        if result:
            logger.info("MAX DISAPPEAR COUNT reached,Need Green Mark")
            return True
        result |= self._disappear_timer.reached()
        if result:
            logger.info("MAX DISAPPEAR TIME reached,Need Green Mark")
            return True
        return result

    def green_mark_with_area(self, area=None, interval=1.5):
        """
            点击区域尝试添加绿标，不保证添加成功
        @param area: 格式 x,y,w,h
        @type area:
        @return:
        @rtype:
        """
        if area is None:
            area = self._green_mark_click_roi
        if area is None or area[2] <= 0 or area[3] <= 0:
            logger.warning("Green Mark with area None,give up")
            return False
        # 用局部 RuleClick 承载本次区域（name 沿用共享规则以保持 interval 计时语义），
        # 不再把 area 写回共享的 C_GREEN_MARK_AREA.roi_front
        click_rule = RuleClick(roi_front=list(area), roi_back=tuple(area),
                               name=self.C_GREEN_MARK_AREA.name)
        if self.click(click_rule, interval=interval):
            # NOTE 防止式神死亡导致的连续点击，程序退出
            self.device.click_record_clear()
            logger.info(f"green mark with area:{area}")
            return True
        return False

    def set_shikigami_name(self, name):
        self._shikigami_name = name

    def start_green_mark(self):
        self._state = GreenMarkState.INITED
        self._disappear_timer.clear()
        self._disappear_count = 0

    def stop_green_mark(self):
        self._state = GreenMarkState.NOT_INIT

    def set_disappear_count(self, count):
        # 设置消失次数，用于（主动触发执行绿标）
        self._disappear_count = count


def change_green_mark(obj):
    obj.old_green_mark = obj.green_mark
    obj.green_mark = obj.ex_green_mark_3_retry


if __name__ == '__main__':
    # 读取图片,然后转换为HSV格式 ,使用cv2 matchtemplate 比较
    import cv2
    import numpy as np


    def detect_green_marker_with_template(image_path, template_path):
        # 读取图片
        image = cv2.imread(image_path)
        if image is None:
            logger.error(f"Failed to read image from {image_path}")
            return None

        # 读取模板图片
        template = cv2.imread(template_path)
        if template is None:
            logger.error(f"Failed to read template from {template_path}")
            return None

        # 转换为HSV格式
        image = cv2.cvtColor(image, cv2.COLOR_BGR2HLS)
        template = cv2.cvtColor(template, cv2.COLOR_BGR2HLS)
        #
        # image_h, image_s, image_v = cv2.split(image)
        # template_h, template_s, template_v = cv2.split(template)
        # image_s_norm = cv2.normalize(image_s, None, 0, 255, cv2.NORM_MINMAX)
        # image_v_norm = cv2.normalize(image_v, None, 0, 255, cv2.NORM_MINMAX)
        # template_s_norm = cv2.normalize(template_s, None, 0, 255, cv2.NORM_MINMAX)
        # template_v_norm = cv2.normalize(template_v, None, 0, 255, cv2.NORM_MINMAX)

        # clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
        # image = clahe.apply(image_v)
        # template = clahe.apply(template_v)

        # 合并增强后的 HSV 通道
        # image_enhanced_hsv = cv2.merge([image_h, image_s, image_v])
        # template_enhanced_hsv = cv2.merge([template_h, template_s, template_v])

        # 合并归一化后的 HSV 通道
        # image = cv2.merge([image_h, image_s_norm, image_v_norm])
        # template = cv2.merge([template_h, template_s_norm, template_v_norm])

        # 使用matchTemplate进行比较
        result = cv2.matchTemplate(image, template, cv2.TM_CCOEFF_NORMED)
        min_val, max_val, min_loc, max_loc = cv2.minMaxLoc(result)

        # 获取匹配结果的位置和相似度
        top_left = max_loc
        h, w = template.shape[:2]
        bottom_right = (top_left[0] + w, top_left[1] + h)

        # 绘制矩形框标记匹配区域（可选）
        cv2.rectangle(image, top_left, bottom_right, (0, 255, 0), 2)

        # 返回匹配结果
        return {
            "position": top_left,
            "similarity": max_val,
            "image": image
        }


    # 示例调用
    result = detect_green_marker_with_template("E:\\111.png", "E:\\same.png")
    if result:
        logger.info(f"Match found at position: {result['position']} with similarity: {result['similarity']}")
    else:
        logger.info("No match found.")

    result = detect_green_marker_with_template("E:\\111.png", "E:\\diff.png")
    if result:
        logger.info(f"Match found at position: {result['position']} with similarity: {result['similarity']}")
    else:
        logger.info("No match found.")

    result = detect_green_marker_with_template("E:\\222.png", "E:\\gb_prepare_highlight.png")
    if result:
        logger.info(f"Match found at position: {result['position']} with similarity: {result['similarity']}")
    else:
        logger.info("No match found.")

    result = detect_green_marker_with_template("E:\\222.png", "E:\\gb_prepare_dark.png")
    if result:
        logger.info(f"Match found at position: {result['position']} with similarity: {result['similarity']}")
    else:
        logger.info("No match found.")
