import functools
import threading

import cv2
import numpy as np


from module.base.utils import color_similarity_2d, load_image
# from module.ocr.ocr import Ocr
from module.ocr.base_ocr import BaseCor




def apply_mask(image, mask):
    image16 = image.astype(np.uint16)
    mask16 = mask.astype(np.uint16)
    mask16 = cv2.merge([mask16, mask16, mask16])
    image16 = cv2.multiply(image16, mask16)
    # cv2.multiply(image16, mask16, dst=image16)
    image16 = cv2.convertScaleAbs(image16, alpha=1 / 255)
    # cv2.convertScaleAbs(image16, alpha=1 / 255, dst=image16)
    # Image.fromarray(image16.astype(np.uint8)).show()
    return image16.astype(np.uint8)


class VerticalText(BaseCor):
    # detect_and_ocr 会临时改写共享模型属性，用锁串行化 VerticalText 调用方，
    # 避免并发 OCR 互相覆盖 box_thresh / text_recognizer / detect_and_ocr
    _model_patch_lock = threading.RLock()

    @staticmethod
    def rotate_image(image):
        height, width = image.shape[0:2]
        if height * 1.0 / width >= 1.5:
            image = np.rot90(image)
            return image
        return image

    def detect_and_ocr(self, *args, **kwargs):
        model = self.model
        if getattr(model, "is_proxy", False):
            params = {"drop_score": 0.1, "box_thresh": 0.2, "vertical": True}
            for key in list(params.keys()):
                if key in kwargs:
                    params.pop(key)
            return model.detect_and_ocr(*args, **params, **kwargs)
        with VerticalText._model_patch_lock:
            detector = model.text_detector
            # Try hard to lower TextSystem.box_thresh
            backup = detector.box_thresh
            # Patch text_recognizer
            text_recognizer = model.text_recognizer
            detect_and_ocr = model.detect_and_ocr
            # Lower drop_score
            lower_score = functools.partial(detect_and_ocr, drop_score=0.1)

            def vertical_text_recognizer(img_crop_list):
                img_crop_list = [VerticalText.rotate_image(i) for i in img_crop_list]
                result = text_recognizer(img_crop_list)
                return result

            try:
                detector.box_thresh = 0.2
                model.text_recognizer = vertical_text_recognizer
                model.detect_and_ocr = lower_score
                result = super().detect_and_ocr(*args, **kwargs)
            finally:
                detector.box_thresh = backup
                model.text_recognizer = text_recognizer
                model.detect_and_ocr = detect_and_ocr
            return result


class StoneOcr(VerticalText):
    def pre_process(self, image):
        yuv = cv2.cvtColor(image, cv2.COLOR_RGB2YUV)
        _, u, _ = cv2.split(yuv)
        cv2.subtract(128, u, dst=u)
        cv2.multiply(u, 8, dst=u)

        color = color_similarity_2d(image, color=(234, 213, 181))
        hsv = cv2.cvtColor(image, cv2.COLOR_RGB2HSV)
        _, _, v = cv2.split(hsv)
        image = apply_mask(image, u)
        image = apply_mask(image, color)
        image = apply_mask(image, v)

        cv2.convertScaleAbs(image, alpha=3, dst=image)
        cv2.subtract((255, 255, 255, 0), image, dst=image)

        # from PIL import Image
        # Image.fromarray(image.astype(np.uint8)).show()
        return image


if __name__ == '__main__':
    from tasks.SixRealms.assets import SixRealmsAssets
    file = r'C:\Users\Ryland\Desktop\Desktop\20.png'
    image = load_image(file)
    ocr = StoneOcr(roi=(0,0,1280,720), area=(0,0,1280,720), mode="Full", method="Default", keyword="", name="ocr_map")
    results = ocr.detect_and_ocr(image)
    for r in results:
        print(r.box, r.ocr_text)
