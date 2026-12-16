import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from module.base.path_safety import PathSafetyError
from module.server import log_service, log_stats


class LogStatsSafetyTests(unittest.TestCase):
    def test_traversal_script_name_is_rejected(self):
        svc = log_stats.LogStatsService()
        for bad in ("../config/auth", r"..\..\secret", "oas:1", "CON", "bad.", ""):
            with self.subTest(bad=bad):
                with self.assertRaises(PathSafetyError):
                    svc.build_stats(bad, date(2026, 12, 1))
                with self.assertRaises(PathSafetyError):
                    svc.list_available_dates(bad)

    def test_underscore_script_name_aligns_between_log_service_and_log_stats(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp) / "log"
            log_dir.mkdir(parents=True)
            sample = log_dir / "2026-12-01_chess.txt"
            sample.write_text(
                "2026-12-01 10:00:00.000 | logger.py:001 | INFO | ════════════════════ START ════════════════════\n",
                encoding="utf-8",
            )
            with mock.patch.object(log_stats, "LOG_ROOT", log_dir), mock.patch.object(
                log_service, "LOG_ROOT", log_dir
            ):
                stats_svc = log_stats.LogStatsService()
                dates = stats_svc.list_available_dates("chess_e2e")
                self.assertEqual(dates["dates"], ["2026-12-01"])

                browser = log_service.LogBrowserService()
                files = browser.list_log_files("chess_e2e")
                self.assertEqual([f.file_name for f in files], ["2026-12-01_chess.txt"])

    def test_exact_underscore_file_still_matches_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp) / "log"
            log_dir.mkdir(parents=True)
            exact = log_dir / "2026-12-01_my_a.txt"
            exact.write_text("2026-12-01 10:00:00.000 | a.py:1 | INFO | hi\n", encoding="utf-8")
            with mock.patch.object(log_stats, "LOG_ROOT", log_dir), mock.patch.object(
                log_service, "LOG_ROOT", log_dir
            ):
                stats_svc = log_stats.LogStatsService()
                self.assertEqual(
                    stats_svc._log_path("my_a", date(2026, 12, 1)),
                    exact.resolve(),
                )
                browser = log_service.LogBrowserService()
                files = browser.list_log_files("my_a")
                self.assertEqual([f.file_name for f in files], ["2026-12-01_my_a.txt"])


if __name__ == "__main__":
    unittest.main()
