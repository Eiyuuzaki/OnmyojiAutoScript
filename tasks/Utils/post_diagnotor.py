import numpy as np
from enum import Enum

from module.logger import logger

from tasks.GlobalGame.assets import GlobalGameAssets
from tasks.SoulsTidy.assets import SoulsTidyAssets


class AnalyzeType(str, Enum):
    NONE = "none"
    SoulOverflow = "soul_overflow"


class PostDiagnotor(GlobalGameAssets, SoulsTidyAssets):
    def handle(self, e: Exception, command: str, image: np.ndarray) -> AnalyzeType:
        # 诊断本身不能抛异常：否则会覆盖原始异常，掩盖真正的失败原因
        try:
            if image is None or getattr(image, 'size', 0) == 0:
                return AnalyzeType.NONE
            if self.I_ST_SOUL_OVERFLOW.match(image) and \
                    (self.I_UI_CONFIRM_SAMLL.match(image) or self.I_UI_GOTIT_SMALL.match(image)):
                logger.warning(f"Detect soul overflow, command: {command}")
                return AnalyzeType.SoulOverflow
        except Exception as diag_error:
            logger.warning(f"PostDiagnotor failed: {diag_error}")
        return AnalyzeType.NONE
