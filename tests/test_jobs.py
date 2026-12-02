"""Unit tests for the shared GUI JobCoordinator."""

from __future__ import annotations

import unittest

from chapelsound.gui.jobs import JobCoordinator, JobSnapshot


class TestJobCoordinator(unittest.TestCase):
    def test_exclusive_jobs_prevent_concurrent_runs(self) -> None:
        jobs = JobCoordinator()
        snapshots: list[JobSnapshot] = []
        jobs.subscribe(snapshots.append)

        token1 = jobs.begin_job("namer_pipeline", "Organising", total=4)
        self.assertIsNotNone(token1)
        self.assertTrue(jobs.is_busy())
        self.assertFalse(jobs.can_begin("manual_conversion"))
        self.assertIsNone(jobs.begin_job("manual_conversion", "Manual", total=2))

        jobs.update_job(token1, fraction=0.5, text="Organising 2 of 4")
        self.assertEqual(jobs.active_label, "Organising 2 of 4")

        jobs.finish_job(token1, summary="Done")
        self.assertFalse(jobs.is_busy())
        self.assertTrue(jobs.can_begin("manual_conversion"))
        self.assertGreaterEqual(len(snapshots), 3)
        self.assertFalse(snapshots[-1].busy)

    def test_cancel_invokes_registered_callback(self) -> None:
        jobs = JobCoordinator()
        cancelled = False

        def _cancel() -> None:
            nonlocal cancelled
            cancelled = True

        token = jobs.begin_job("manual_conversion", "Converting", on_cancel=_cancel)
        self.assertIsNotNone(token)
        self.assertTrue(jobs.cancel_active_job())
        self.assertTrue(cancelled)

    def test_unknown_job_kind_raises(self) -> None:
        jobs = JobCoordinator()
        with self.assertRaises(ValueError):
            jobs.can_begin("unknown_kind")


if __name__ == "__main__":
    unittest.main()
