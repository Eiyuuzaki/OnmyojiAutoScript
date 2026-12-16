import ast
import base64
import json
import tempfile
import unittest
from pathlib import Path

from dev_tools.assets_extract import (
    AssetsExtractor,
    ClickExtractor,
    ImageExtractor,
    ListExtractor,
    OcrExtractor,
    _validate_generated_ast,
)
from module.server.tool import (
    AnnotatorError,
    AnnotatorManager,
    EmulatorCaptureSession,
    MAX_UPLOAD_IMAGE_BYTES,
)


class AssetsExtractSecurityTests(unittest.TestCase):
    def test_description_newline_cannot_inject_python_statement(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "DemoTask"
            res = root / "res"
            res.mkdir(parents=True)
            rule_file = res / "click.json"
            rule_file.write_text(
                json.dumps(
                    [
                        {
                            "itemName": "ok_btn",
                            "roiFront": "10,20,30,40",
                            "roiBack": "0,0,100,100",
                            "description": "hello\n\t__import__('os').system('echo pwned')",
                        }
                    ]
                ),
                encoding="utf-8",
            )
            extractor = AssetsExtractor(str(root))
            extractor.extract()
            generated = (root / "assets.py").read_text(encoding="utf-8")
            _validate_generated_ast(generated)
            tree = ast.parse(generated)
            cls = [n for n in tree.body if isinstance(n, ast.ClassDef)][0]
            self.assertEqual(len(cls.body), 1)
            self.assertIsInstance(cls.body[0], ast.Assign)

    def test_malicious_item_name_is_rejected(self):
        with self.assertRaises(ValueError):
            ClickExtractor(
                "click.json",
                [
                    {
                        "itemName": "a = __import__('os').system('calc') #",
                        "roiFront": "1,2,3,4",
                        "roiBack": "1,2,3,4",
                        "description": "",
                    }
                ],
            )

    def test_malicious_roi_is_rejected(self):
        with self.assertRaises(ValueError):
            ClickExtractor(
                "click.json",
                [
                    {
                        "itemName": "btn",
                        "roiFront": "1,2,3,__import__('os').system('id')",
                        "roiBack": "1,2,3,4",
                        "description": "",
                    }
                ],
            )

    def test_ocr_keyword_and_image_quotes_are_safely_escaped(self):
        out = OcrExtractor(
            "ocr.json",
            [
                {
                    "itemName": "title_ocr",
                    "roiFront": "1,2,3,4",
                    "roiBack": "1,2,3,4",
                    "mode": "Single",
                    "method": "Default",
                    "keyword": 'a"), __import__("os").system("x"), ("b',
                    "description": "line1\r\nline2",
                }
            ],
        ).result
        source = (
            "from module.atom.ocr import RuleOcr\n"
            "class DemoAssets:\n" + out
        )
        _validate_generated_ast(source)

    def test_list_chinese_items_are_quoted_and_validated(self):
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path.cwd()
            root = Path(tmp) / "ListTask"
            res = root / "res"
            res.mkdir(parents=True)
            json_file = res / "list.json"
            payload = {
                "name": "boss_list",
                "direction": "vertical",
                "type": "ocr",
                "roiBack": "0,0,100,100",
                "description": "中文列表\n第二行",
                "list": [
                    {"itemName": '业原火"引号', "roiFront": "0,0,50,20"},
                    {"itemName": "觉醒材料", "roiFront": "0,20,50,20"},
                ],
            }
            json_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            orig_rel = Path.relative_to
            # ListExtractor resolves relative to cwd, test via cwd-relative temp path inside OAS
            del orig_rel, cwd
            with tempfile.TemporaryDirectory(dir=Path.cwd() / "log") as local_tmp:
                ltask = Path(local_tmp) / "ListTask"
                lres = ltask / "res"
                lres.mkdir(parents=True)
                ljson = lres / "list.json"
                ljson.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                ext = AssetsExtractor(str(ltask))
                ext.extract()
                generated = (ltask / "assets.py").read_text(encoding="utf-8")
                _validate_generated_ast(generated)
                self.assertIn('\\"引号', generated)

    def test_ast_validator_rejects_arbitrary_calls(self):
        bad = (
            "from module.atom.click import RuleClick\n"
            "class EvilAssets:\n"
            "\tX = __import__('os').system('id')\n"
        )
        with self.assertRaises(ValueError):
            _validate_generated_ast(bad)


class AnnotatorManagerSecurityTests(unittest.TestCase):
    def setUp(self):
        self.manager = AnnotatorManager()

    def tearDown(self):
        self.manager.shutdown()

    def test_normalize_rejects_code_injection_item_name(self):
        with self.assertRaises(AnnotatorError):
            self.manager._normalize_click_rules(
                [
                    {
                        "itemName": "bad\n__import__('os')",
                        "roiFront": "1,2,3,4",
                        "roiBack": "1,2,3,4",
                    }
                ]
            )

    def test_normalize_rejects_nan_and_traversal_image_name(self):
        with self.assertRaises(AnnotatorError):
            self.manager._parse_roi("0,0,nan,10")
        with self.assertRaises(AnnotatorError):
            self.manager._normalize_image_rules(
                [
                    {
                        "itemName": "ok_img",
                        "imageName": "../escape.png",
                        "roiFront": "0,0,10,10",
                        "roiBack": "0,0,10,10",
                        "threshold": 0.8,
                    }
                ]
            )

    def test_upload_rejects_oversized_payload(self):
        snap = self.manager.create_session()
        sid = snap["session_id"]
        oversized = base64.b64encode(b"x" * (MAX_UPLOAD_IMAGE_BYTES + 64)).decode("ascii")
        with self.assertRaises(AnnotatorError) as ctx:
            self.manager.save_uploaded_images_base64(
                sid, [{"name": "huge.png", "content_base64": oversized}]
            )
        self.assertEqual(ctx.exception.status_code, 413)

    def test_emulator_capture_frame_seq_deduplicates_identical_frame(self):
        cap = EmulatorCaptureSession("s1")
        cap.state = "running"
        cap._latest_jpeg = b"\xff\xd8frame1\xff\xd9"
        cap._frame_seq = 1

        frame, seq = cap.latest_jpeg_if_newer(0)
        self.assertEqual(frame, b"\xff\xd8frame1\xff\xd9")
        self.assertEqual(seq, 1)

        # Unchanged seq yields None instead of busy-looping duplicate bytes.
        frame2, seq2 = cap.latest_jpeg_if_newer(seq)
        self.assertIsNone(frame2)
        self.assertEqual(seq2, 1)

        cap._latest_jpeg = b"\xff\xd8frame2\xff\xd9"
        cap._frame_seq = 2
        frame3, seq3 = cap.latest_jpeg_if_newer(seq2)
        self.assertEqual(frame3, b"\xff\xd8frame2\xff\xd9")
        self.assertEqual(seq3, 2)


if __name__ == "__main__":
    unittest.main()
