# This Python file uses the following encoding: utf-8
# @author runhey
# github https://github.com/runhey
from PySide6.QtCore import QUrl, Property, Slot
from PySide6.QtGui import QImage, QPainter
from PySide6.QtQuick import QQuickPaintedItem

from module.logger import logger


class PaintImage(QQuickPaintedItem):

    def __init__(self, parent=None):
        super().__init__(parent)
        self._image = QImage()

    def paint(self, painter: QPainter):
        if self._image.isNull():
            logger.error("image is null")
            return
        painter.drawImage(self.boundingRect(), self._image)

    def image(self):
        return self._image

    def set_image(self, image: QImage):
        if self._image == image:
            return None
        self._image = image
        # 更新会触发paint事件
        self.update()

    @Slot(str)
    def set_local(self, image_name: str):
        url = QUrl(image_name)
        if not url.isLocalFile():
            logger.error("image path must be a local file URL")
            return
        image_name = url.toLocalFile()
        if not image_name:
            logger.error("image path must not be empty")
            return

        if self._image.load(image_name):
            logger.info("load image success")
            self.update()
        else:
            logger.error("load image failed")
            return

    image = Property(QImage, fget=image, fset=set_image, notify=logger.info)

    @Slot(str, str)
    def save_target_image(self, roi: str, file: str) -> None:
        """
        保存目标图片
        :param file: 保存的文件名
        :param roi: 截图的范围 文本如"0,0,100,100"
        :return:
        """
        if not isinstance(roi, str):
            logger.error("roi must be str")
            return
        if not roi:
            return
        if not isinstance(file, str):
            logger.error("file must be str")
            return
        if not file:
            return

        parts = roi.split(',')
        if len(parts) != 4:
            logger.error("roi must contain four integers")
            return
        try:
            x, y, width, height = map(int, parts)
        except ValueError:
            logger.error("roi must contain four integers")
            return
        if self._image.isNull():
            logger.error("image is null")
            return
        if (
            x < 0 or y < 0 or width <= 0 or height <= 0
            or x + width > self._image.width()
            or y + height > self._image.height()
        ):
            logger.error("roi is outside image bounds")
            return

        roi_image = self._image.copy(x, y, width, height)
        if roi_image.isNull() or not roi_image.save(file):
            logger.error(f"save target image {file} failed")
            return
        logger.info(f"save target image {file} success")
