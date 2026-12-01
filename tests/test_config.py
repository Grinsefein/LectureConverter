"""Tests for runtime configuration helpers, especially logging fallback."""

from __future__ import annotations

import logging
from pathlib import Path
import queue
import tempfile
import unittest

from chapelsound.config import GuiLogHandler, setup_logger


class TestLoggerSetup(unittest.TestCase):
    def test_unwritable_log_path_uses_gui_log_without_console(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            blocker = Path(td) / "not-a-directory"
            blocker.write_text("x", encoding="utf-8")
            log_queue: queue.Queue[str] = queue.Queue()
            logger = setup_logger(
                blocker / "logs" / "app.log",
                gui_queue=log_queue,
                logger_name="test_logger_fallback",
            )
            try:
                self.assertTrue(
                    any(isinstance(h, GuiLogHandler) for h in logger.handlers)
                )
                self.assertFalse(
                    any(
                        isinstance(h, logging.StreamHandler)
                        for h in logger.handlers
                    )
                )

                logger.info("still logging")
                lines: list[str] = []
                while not log_queue.empty():
                    lines.append(log_queue.get_nowait())
                self.assertTrue(
                    any("File logging unavailable" in line for line in lines)
                )
                self.assertTrue(any("still logging" in line for line in lines))
            finally:
                for handler in list(logger.handlers):
                    handler.close()
                logger.handlers.clear()


if __name__ == "__main__":
    unittest.main()
