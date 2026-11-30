"""Lossless and lossy output verification for the archive pipeline.

The archive pipeline never deletes a source WAV until both derived files have
been checked:

* FLAC is decoded back to the same canonical PCM as the WAV and compared with
  SHA-256.  This is an exact, bit-level check when the FLAC is an unprocessed
  source master.
* MP3 is lossy, so an exact hash is impossible.  We decode both the MP3 and a
  processed reference made from the source, then compare duration, overall
  level/peak, and the short-window RMS envelope shape.

No third-party packages are used here; ffmpeg/ffprobe are already required by
ChapelSound.
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass, field
import hashlib
import math
import os
from pathlib import Path
import subprocess
import sys
import threading

from chapelsound.ffmpeg_runner import (
    build_audio_filter_chain,
    find_ffprobe_executable,
)
from chapelsound.models import ConversionOptions

# Lossy verification thresholds.  These are deliberately generous enough to
# accommodate MP3 encoder delay and normal encoder variation, but strict
# enough to catch a wrong or truncated file.
MP3_DURATION_TOLERANCE_SEC = 0.35
MP3_DURATION_TOLERANCE_RATIO = 0.01
MP3_ENVELOPE_CORRELATION_MIN = 0.98
MP3_RMS_RELATIVE_DIFF_MAX = 0.25
MP3_PEAK_RELATIVE_DIFF_MAX = 0.35
ENVELOPE_WINDOW_SEC = 0.25
ENVELOPE_SAMPLE_RATE = 8000
ENVELOPE_MAX_LAG_SEC = 0.50
SILENCE_RMS_THRESHOLD = 1e-4


@dataclass(frozen=True)
class AudioInfo:
    """Minimal audio stream description returned by ffprobe."""

    duration: float | None
    sample_rate: int
    channels: int
    sample_fmt: str
    codec: str


@dataclass(frozen=True)
class VerifyResult:
    """Outcome of one verification pass."""

    ok: bool
    reason: str = ""
    details: dict[str, float | str] = field(default_factory=dict)


@dataclass(frozen=True)
class PcmStats:
    """Lightweight statistics collected while streaming PCM samples."""

    duration: float
    rms: float
    peak: float
    envelope: tuple[float, ...]


def _creation_flags() -> int:
    return subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def probe_audio_info(
    path: Path,
    ffmpeg_exe: str = "ffmpeg",
    cancel_event: threading.Event | None = None,
) -> AudioInfo | None:
    """Read audio stream information using ffprobe, returning ``None`` on error."""
    if cancel_event is not None and cancel_event.is_set():
        return None
    ffprobe_exe = find_ffprobe_executable(ffmpeg_exe)
    if not ffprobe_exe:
        return None
    cmd = [
        ffprobe_exe,
        "-v",
        "error",
        "-select_streams",
        "a:0",
        "-show_entries",
        "stream=codec_name,sample_rate,channels,sample_fmt,duration",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1",
        str(path),
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            creationflags=_creation_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None

    values: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        key, _, value = line.partition("=")
        if key:
            values[key.strip()] = value.strip()

    try:
        sample_rate = int(values.get("sample_rate", "0") or 0)
        channels = int(values.get("channels", "0") or 0)
    except ValueError:
        return None
    if sample_rate <= 0 or channels <= 0:
        return None

    duration_text = values.get("duration") or values.get("DURATION") or ""
    duration: float | None
    try:
        duration = float(duration_text) if duration_text else None
    except ValueError:
        duration = None
    return AudioInfo(
        duration=duration,
        sample_rate=sample_rate,
        channels=channels,
        sample_fmt=values.get("sample_fmt", ""),
        codec=values.get("codec_name", ""),
    )


def _stream_stdout(
    cmd: list[str],
    cancel_event: threading.Event | None,
    chunk_size: int = 1024 * 1024,
):
    """Yield raw stdout chunks from a subprocess, honouring cancellation."""
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=_creation_flags(),
    )
    stderr_chunks: list[bytes] = []

    def _drain_stderr() -> None:
        if proc.stderr is None:
            return
        try:
            for line in proc.stderr:
                stderr_chunks.append(line)
        except Exception:
            pass

    reader = threading.Thread(target=_drain_stderr, daemon=True)
    reader.start()
    cancelled = False
    try:
        if proc.stdout is None:
            return
        while True:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                proc.terminate()
                break
            chunk = proc.stdout.read(chunk_size)
            if not chunk:
                break
            yield chunk
        proc.wait()
    finally:
        if cancelled:
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        reader.join(timeout=2.0)
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()

    if cancelled:
        raise InterruptedError("Verification cancelled")
    if proc.returncode != 0:
        error_text = b"".join(stderr_chunks).decode("utf-8", "replace").strip()
        raise OSError(error_text or f"ffmpeg exited with code {proc.returncode}")


def _pcm_encoding(info: AudioInfo) -> tuple[str, str]:
    if info.sample_fmt.startswith(("flt", "dbl")):
        return "f32le", "pcm_f32le"
    return "s32le", "pcm_s32le"


def _canonical_pcm_command(
    path: Path,
    info: AudioInfo,
    ffmpeg_exe: str,
) -> list[str]:
    container, codec = _pcm_encoding(info)
    return [
        ffmpeg_exe,
        "-v",
        "error",
        "-nostdin",
        "-i",
        str(path),
        "-vn",
        "-map",
        "0:a:0",
        "-ar",
        str(info.sample_rate),
        "-ac",
        str(info.channels),
        "-f",
        container,
        "-acodec",
        codec,
        "-",
    ]


def _canonical_pcm_sha256(
    path: Path,
    info: AudioInfo,
    ffmpeg_exe: str,
    cancel_event: threading.Event | None,
) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    for chunk in _stream_stdout(
        _canonical_pcm_command(path, info, ffmpeg_exe), cancel_event
    ):
        digest.update(chunk)
        total += len(chunk)
    return digest.hexdigest(), total


def verify_lossless(
    reference: Path,
    candidate: Path,
    ffmpeg_exe: str = "ffmpeg",
    cancel_event: threading.Event | None = None,
) -> VerifyResult:
    """Verify that ``candidate`` decodes to the same PCM as ``reference``."""
    if not reference.is_file():
        return VerifyResult(False, f"Reference file not found: {reference}")
    if not candidate.is_file():
        return VerifyResult(False, f"Candidate file not found: {candidate}")

    ref_info = probe_audio_info(reference, ffmpeg_exe, cancel_event)
    cand_info = probe_audio_info(candidate, ffmpeg_exe, cancel_event)
    if ref_info is None or cand_info is None:
        return VerifyResult(False, "Could not probe audio stream with ffprobe")
    if (
        ref_info.sample_rate != cand_info.sample_rate
        or ref_info.channels != cand_info.channels
    ):
        return VerifyResult(
            False,
            "Lossless output has different sample rate or channel count",
            {
                "reference_rate": ref_info.sample_rate,
                "candidate_rate": cand_info.sample_rate,
                "reference_channels": ref_info.channels,
                "candidate_channels": cand_info.channels,
            },
        )

    try:
        ref_hash, ref_bytes = _canonical_pcm_sha256(
            reference, ref_info, ffmpeg_exe, cancel_event
        )
        cand_hash, cand_bytes = _canonical_pcm_sha256(
            candidate, cand_info, ffmpeg_exe, cancel_event
        )
    except InterruptedError:
        return VerifyResult(False, "Verification cancelled")
    except OSError as exc:
        return VerifyResult(False, f"Could not decode audio for verification: {exc}")

    if not ref_hash or not cand_hash or ref_bytes != cand_bytes:
        return VerifyResult(
            False,
            "Lossless PCM length mismatch",
            {"reference_bytes": ref_bytes, "candidate_bytes": cand_bytes},
        )
    if ref_hash != cand_hash:
        return VerifyResult(
            False,
            "Lossless PCM content mismatch",
            {"reference_sha256": ref_hash, "candidate_sha256": cand_hash},
        )
    return VerifyResult(
        True,
        "",
        {"sha256": ref_hash, "pcm_bytes": ref_bytes},
    )


def _pcm_stats_command(
    path: Path,
    ffmpeg_exe: str,
    filter_chain: str,
) -> list[str]:
    cmd = [
        ffmpeg_exe,
        "-v",
        "error",
        "-nostdin",
        "-i",
        str(path),
        "-vn",
        "-map",
        "0:a:0",
    ]
    if filter_chain.strip():
        cmd.extend(["-af", filter_chain.strip()])
    cmd.extend(
        [
            "-ar",
            str(ENVELOPE_SAMPLE_RATE),
            "-ac",
            "1",
            "-f",
            "s16le",
            "-acodec",
            "pcm_s16le",
            "-",
        ]
    )
    return cmd


def _stream_pcm_stats(
    path: Path,
    ffmpeg_exe: str,
    filter_chain: str,
    cancel_event: threading.Event | None,
) -> PcmStats:
    window_samples = max(1, int(ENVELOPE_WINDOW_SEC * ENVELOPE_SAMPLE_RATE))
    window_sum = 0.0
    window_count = 0
    total_samples = 0
    sum_squares = 0.0
    peak = 0.0
    envelope: list[float] = []
    carry = b""
    to_int16 = sys.byteorder == "big"

    for chunk in _stream_stdout(
        _pcm_stats_command(path, ffmpeg_exe, filter_chain), cancel_event
    ):
        data = carry + chunk
        usable = len(data) - (len(data) % 2)
        carry = data[usable:]
        if usable <= 0:
            continue
        samples = array("h")
        samples.frombytes(data[:usable])
        if to_int16:
            samples.byteswap()
        for sample in samples:
            value = float(sample)
            abs_value = abs(value)
            if abs_value > peak:
                peak = abs_value
            sum_squares += value * value
            window_sum += value * value
            window_count += 1
            total_samples += 1
            if window_count >= window_samples:
                envelope.append(
                    math.sqrt(window_sum / window_count) / 32768.0
                )
                window_sum = 0.0
                window_count = 0

    if window_count:
        envelope.append(math.sqrt(window_sum / window_count) / 32768.0)
    duration = total_samples / float(ENVELOPE_SAMPLE_RATE)
    rms = math.sqrt(sum_squares / total_samples) / 32768.0 if total_samples else 0.0
    return PcmStats(
        duration=duration,
        rms=rms,
        peak=peak / 32768.0,
        envelope=tuple(envelope),
    )


def _pearson(a: list[float], b: list[float]) -> float:
    if len(a) < 2 or len(b) < 2:
        return 1.0
    mean_a = sum(a) / len(a)
    mean_b = sum(b) / len(b)
    da = [value - mean_a for value in a]
    db = [value - mean_b for value in b]
    var_a = sum(value * value for value in da)
    var_b = sum(value * value for value in db)
    if var_a <= 1e-18 and var_b <= 1e-18:
        return 1.0
    if var_a <= 1e-18 or var_b <= 1e-18:
        return 0.0
    return sum(x * y for x, y in zip(da, db, strict=False)) / math.sqrt(var_a * var_b)


def envelope_correlation(
    reference: tuple[float, ...] | list[float],
    candidate: tuple[float, ...] | list[float],
) -> float:
    """Return the best Pearson correlation over small envelope time shifts."""
    ref = list(reference)
    cand = list(candidate)
    if not ref or not cand:
        return 0.0
    max_lag = max(1, int(round(ENVELOPE_MAX_LAG_SEC / ENVELOPE_WINDOW_SEC)))
    best = -1.0
    for lag in range(-max_lag, max_lag + 1):
        if lag >= 0:
            a = ref
            b = cand[lag:]
        else:
            a = ref[-lag:]
            b = cand
        overlap = min(len(a), len(b))
        if overlap < 2:
            continue
        score = _pearson(a[:overlap], b[:overlap])
        if score > best:
            best = score
    return best


def verify_lossy(
    reference: Path,
    candidate: Path,
    options: ConversionOptions,
    ffmpeg_exe: str = "ffmpeg",
    cancel_event: threading.Event | None = None,
) -> VerifyResult:
    """Verify a lossy candidate against a reference processed like the encoder."""
    if not reference.is_file():
        return VerifyResult(False, f"Reference file not found: {reference}")
    if not candidate.is_file():
        return VerifyResult(False, f"Candidate file not found: {candidate}")

    ref_info = probe_audio_info(reference, ffmpeg_exe, cancel_event)
    cand_info = probe_audio_info(candidate, ffmpeg_exe, cancel_event)
    if ref_info is None or cand_info is None:
        return VerifyResult(False, "Could not probe audio stream with ffprobe")

    filter_chain = build_audio_filter_chain(options, apply_filters=True)
    try:
        ref_stats = _stream_pcm_stats(
            reference, ffmpeg_exe, filter_chain, cancel_event
        )
        cand_stats = _stream_pcm_stats(candidate, ffmpeg_exe, "", cancel_event)
    except InterruptedError:
        return VerifyResult(False, "Verification cancelled")
    except OSError as exc:
        return VerifyResult(False, f"Could not decode audio for verification: {exc}")

    details: dict[str, float | str] = {
        "reference_duration": ref_stats.duration,
        "candidate_duration": cand_stats.duration,
        "reference_rms": ref_stats.rms,
        "candidate_rms": cand_stats.rms,
        "reference_peak": ref_stats.peak,
        "candidate_peak": cand_stats.peak,
    }

    duration_tolerance = max(
        MP3_DURATION_TOLERANCE_SEC,
        ref_stats.duration * MP3_DURATION_TOLERANCE_RATIO,
    )
    duration_diff = abs(ref_stats.duration - cand_stats.duration)
    details["duration_diff"] = duration_diff
    if duration_diff > duration_tolerance:
        return VerifyResult(
            False,
            f"Duration differs by {duration_diff:.2f}s (limit {duration_tolerance:.2f}s)",
            details,
        )

    if ref_stats.rms <= SILENCE_RMS_THRESHOLD:
        if cand_stats.rms > SILENCE_RMS_THRESHOLD * 10:
            return VerifyResult(False, "Reference is silent but output is not", details)
        return VerifyResult(True, "", details)

    rms_diff = abs(cand_stats.rms - ref_stats.rms) / ref_stats.rms
    details["rms_relative_diff"] = rms_diff
    if rms_diff > MP3_RMS_RELATIVE_DIFF_MAX:
        return VerifyResult(
            False,
            f"Overall level differs by {rms_diff * 100:.0f}% "
            f"(limit {MP3_RMS_RELATIVE_DIFF_MAX * 100:.0f}%)",
            details,
        )

    peak_diff = abs(cand_stats.peak - ref_stats.peak) / max(ref_stats.peak, 1e-9)
    details["peak_relative_diff"] = peak_diff
    if peak_diff > MP3_PEAK_RELATIVE_DIFF_MAX:
        return VerifyResult(
            False,
            f"Peak level differs by {peak_diff * 100:.0f}% "
            f"(limit {MP3_PEAK_RELATIVE_DIFF_MAX * 100:.0f}%)",
            details,
        )

    correlation = envelope_correlation(ref_stats.envelope, cand_stats.envelope)
    details["envelope_correlation"] = correlation
    if correlation < MP3_ENVELOPE_CORRELATION_MIN:
        return VerifyResult(
            False,
            f"Audio envelope correlation {correlation:.4f} is below "
            f"{MP3_ENVELOPE_CORRELATION_MIN:.2f}",
            details,
        )
    return VerifyResult(True, "", details)
