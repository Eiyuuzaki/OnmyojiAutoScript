# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
import numpy as np

from module.atom.image import RuleImage



class ImageGrid:

    def __init__(self, images: list[RuleImage]):
        self.images = images


    def find_anyone(self, img: np.array) -> RuleImage or None:
        """
        在这些图片中找到其中一个
        :param img:
        :return: 如果没有找到返回None
        """
        for image in self.images:
            if image.match(img):
                return image
        return None

    def find_everyone(self, img: np.array) -> list:
        """
        自下而上查找所有匹配项，返回带对应image对象的排序结果
        :param img: 待匹配图像
        :return: 排序后的列表，每个元素为(image对象, score, (x, y, w, h))，无匹配返回空列表
        """
        matched = []
        # 收集匹配结果时保留来源image
        for image in self.images:
            matches = image.match_all_any(img, threshold=0.8, nms_threshold=0.3)
            for (score, x, y, w, h) in matches:
                matched.append( (image, score, (x, y, w, h)) )

        # 先按y坐标升序排列，再按x坐标升序排列（屏幕坐标系从上到下、从左到右）
        sorted_results = sorted(
            matched,
            key=lambda item: (item[2][1], item[2][0])  # item[2]是坐标元组，依次取y、x值
        )

        return sorted_results
