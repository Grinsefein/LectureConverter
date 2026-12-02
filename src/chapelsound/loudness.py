"""Audio content/loudness analysis built on ffmpeg's loudnorm filter.

The checker answers a simple question before publishing a batch: do these
recordings sit at roughly the same loudness, and are any of them clipped or
unusually quiet?  It only *measures* audio; it never modifies the files.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import math
import os
from pathlib import Path
import re
import threading

from chapelsound.ffmpeg_runner import run_ffmpeg_cancellable

DEFAULT_TARGET_LUFS = -16.0
DEFAULT_TOLERANCE_LU = 3.0
DEFAULT_MAX_TRUE_PEAK_DBTP = -1.0
DEFAULT_MAX_LRA_LU = 20.0

_JSON_BLOCK_RE = re.compile(r"\{[^{}]*\"input_i\"[^{}]*\}", re.DOTALL)


@dataclass(frozen=True)
class LoudnessReport:
    """Result of one loudness measurement."""

    path: Path
    integrated_lufs: float | None = None
    true_peak_dbtp: float | None = None
    lra_lu: float | None = None
    threshold_lufs: float | None = None
    target_lufs: float = DEFAULT_TARGET_LUFS
    tolerance_lu: float = DEFAULT_TOLERANCE_LU
    error: str = ""
    issues: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.error and not self.issues and self.integrated_lufs is not None

    @property
    def delta_lu(self) -> float | None:
        if self.integrated_lufs is None:
            return None
        return self.integrated_lufs - self.target_lufs


@dataclass(frozen=True)
class LoudnessBatch:
    """Summary for a whole batch of recordings."""

    reports: tuple[LoudnessReport, ...] = ()
    target_lufs: float = DEFAULT_TARGET_LUFS
    tolerance_lu: float = DEFAULT_TOLERANCE_LU

    @property
    def measured(self) -> tuple[LoudnessReport, ...]:
        return tuple(
            r for r in self.reports if r.integrated_lufs is not None and not r.error
        )

    @property
    def outliers(self) -> tuple[LoudnessReport, ...]:
        return tuple(r for r in self.reports if not r.ok)

    @property
    def spread_lu(self) -> float | None:
        values = [
            r.integrated_lufs for r in self.measured if r.integrated_lufs is not None
        ]
        if len(values) < 2:
            return None
        return max(values) - min(values)

    @property
    def consistent(self) -> bool:
        if self.outliers:
            return False
        if self.spread_lu is None:
            return len(self.measured) <= 1
        return self.spread_lu <= self.tolerance_lu * 2


def _parse_float(raw: object) -> float | None:
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    # loudnorm reports silence as a very large negative value.
    if value <= -69.0:
        return None
    return value


def parse_loudnorm_json(stderr_text: str) -> dict[str, float | None] | None:
    """Extract the final loudnorm JSON object from ffmpeg's stderr."""
    matches = _JSON_BLOCK_RE.findall(stderr_text or "")
    if not matches:
        return None
    try:
        payload = json.loads(matches[-1])
    except (TypeError, ValueError):
        return None
    return {
        "integrated_lufs": _parse_float(payload.get("input_i")),
        "true_peak_dbtp": _parse_float(payload.get("input_tp")),
        "lra_lu": _parse_float(payload.get("input_lra")),
        "threshold_lufs": _parse_float(payload.get("input_thresh")),
    }


def _evaluate(
    report: LoudnessReport,
    *,
    max_true_peak: float,
    max_lra_lu: float,
) -> LoudnessReport:
    issues: list[str] = []
    if report.integrated_lufs is not None:
        delta = report.integrated_lufs - report.target_lufs
        if abs(delta) > report.tolerance_lu:
            direction = "quiet" if delta < 0 else "loud"
            issues.append(
                f"Too {direction}: {report.integrated_lufs:.1f} LUFS "
                f"({delta:+.1f} LU vs target)"
            )
    else:
        issues.append("No measurable audio (silent or unreadable)")

    if report.true_peak_dbtp is not None and report.true_peak_dbtp > max_true_peak:
        issues.append(
            f"True peak {report.true_peak_dbtp:.1f} dBTP may clip "
            f"(limit {max_true_peak:.1f})"
        )
    if report.lra_lu is not None and report.lra_lu > max_lra_lu:
        issues.append(
            f"Wide dynamic range: {report.lra_lu:.1f} LU "
            f"(limit {max_lra_lu:.1f})"
        )

    return LoudnessReport(
        path=report.path,
        integrated_lufs=report.integrated_lufs,
        true_peak_dbtp=report.true_peak_dbtp,
        lra_lu=report.lra_lu,
        threshold_lufs=report.threshold_lufs,
        target_lufs=report.target_lufs,
        tolerance_lu=report.tolerance_lu,
        error=report.error,
        issues=tuple(i for i in issues if i),
    )


def analyze_loudness(
    path: Path,
    ffmpeg_exe: str = "ffmpeg",
    *,
    target_lufs: float = DEFAULT_TARGET_LUFS,
    tolerance_lu: float = DEFAULT_TOLERANCE_LU,
    max_true_peak: float = DEFAULT_MAX_TRUE_PEAK_DBTP,
    max_lra_lu: float = DEFAULT_MAX_LRA_LU,
    cancel_event: threading.Event | None = None,
    logger: logging.Logger | None = None,
) -> LoudnessReport:
    """Measure integrated loudness, true peak, and LRA for one file."""
    if cancel_event is not None and cancel_event.is_set():
        return LoudnessReport(path=path, error="Cancelled")
    if not path.is_file():
        return LoudnessReport(path=path, error="File not found")

    af = (
        f"loudnorm=I={target_lufs:g}:TP={max_true_peak:g}:LRA=11:"
        "print_format=json"
    )
    cmd = [
        ffmpeg_exe,
        "-hide_banner",
        "-nostats",
        "-i",
        str(path),
        "-vn",
        "-af",
        af,
        "-f",
        "null",
        "-",
    ]
    creation_flags = 0x08000000 if os.name == "nt" else 0
    try:
        returncode, stderr_text, was_cancelled = run_ffmpeg_cancellable(
            cmd, creation_flags, cancel_event or threading.Event()
        )
    except OSError as exc:
        if logger:
            logger.warning("Loudness analysis failed for %s: %s", path, exc)
        return LoudnessReport(path=path, error=f"Could not run ffmpeg: {exc}")

    if was_cancelled:
        return LoudnessReport(path=path, error="Cancelled")
    parsed = parse_loudnorm_json(stderr_text)
    if parsed is None:
        reason = (stderr_text or "").strip().splitlines()
        detail = reason[-1] if reason else f"ffmpeg exited with code {returncode}"
        return LoudnessReport(path=path, error=f"Could not measure audio: {detail}")

    measured = LoudnessReport(
        path=path,
        integrated_lufs=parsed["integrated_lufs"],
        true_peak_dbtp=parsed["true_peak_dbtp"],
        lra_lu=parsed["lra_lu"],
        threshold_lufs=parsed["threshold_lufs"],
        target_lufs=target_lufs,
        tolerance_lu=tolerance_lu,
    )
    return _evaluate(measured, max_true_peak=max_true_peak, max_lra_lu=max_lra_lu)


def analyze_batch(
    paths: list[Path],
    ffmpeg_exe: str = "ffmpeg",
    *,
    target_lufs: float = DEFAULT_TARGET_LUFS,
    tolerance_lu: float = DEFAULT_TOLERANCE_LU,
    max_true_peak: float = DEFAULT_MAX_TRUE_PEAK_DBTP,
    max_lra_lu: float = DEFAULT_MAX_LRA_LU,
    cancel_event: threading.Event | None = None,
    progress_callback=None,
    logger: logging.Logger | None = None,
) -> LoudnessBatch:
    reports: list[LoudnessReport] = []
    total = len(paths)
    for idx, path in enumerate(paths, start=1):
        if cancel_event is not None and cancel_event.is_set():
            break
        if progress_callback is not None:
            progress_callback(idx - 1, total, path.name)
        reports.append(
            analyze_loudness(
                path,
                ffmpeg_exe,
                target_lufs=target_lufs,
                tolerance_lu=tolerance_lu,
                max_true_peak=max_true_peak,
                max_lra_lu=max_lra_lu,
                cancel_event=cancel_event,
                logger=logger,
            )
        )
    if progress_callback is not None:
        progress_callback(len(reports), total, "Done")
    return LoudnessBatch(
        reports=tuple(reports),
        target_lufs=target_lufs,
        tolerance_lu=tolerance_lu,
    )


def format_report_line(report: LoudnessReport) -> str:
    if report.error:
        return f"{report.path.name}: ERROR — {report.error}"
    lufs = (
        f"{report.integrated_lufs:6.1f} LUFS"
        if report.integrated_lufs is not None
        else "   n/a    "
    )
    peak = (
        f"{report.true_peak_dbtp:5.1f} dBTP"
        if report.true_peak_dbtp is not None
        else "  n/a      "
    )
    status = "OK" if report.ok else "; ".join(report.issues) or "Check"
    return f"{report.path.name}: {lufs} | {peak} | {status}"
