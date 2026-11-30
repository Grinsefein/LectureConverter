"""FFmpeg and FFprobe discovery, duration probing, command building, and runner."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
import os
from pathlib import Path
import subprocess
import shutil
import threading
import time

from chapelsound.config import APP_DIR
from chapelsound.models import ConversionOptions


def find_ffmpeg_executable() -> str | None:
    """Locate ffmpeg in local app folders first, then system PATH."""
    exe_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    for candidate in (APP_DIR / "bin" / exe_name, APP_DIR / exe_name):
        if candidate.is_file():
            return str(candidate)
    return shutil.which("ffmpeg")


def find_ffprobe_executable(ffmpeg_exe: str | None = None) -> str | None:
    """Locate ffprobe next to ffmpeg, in local app folders, or on PATH."""
    exe_name = "ffprobe.exe" if os.name == "nt" else "ffprobe"
    candidates: list[Path] = []
    if ffmpeg_exe:
        exe_path = Path(ffmpeg_exe)
        if exe_path.parent != Path("."):
            candidates.append(exe_path.with_name(exe_name))
    candidates.extend((APP_DIR / "bin" / exe_name, APP_DIR / exe_name))
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return shutil.which("ffprobe")


def probe_audio_duration(
    path: Path,
    ffmpeg_exe: str = "ffmpeg",
    cancel_event: threading.Event | None = None,
) -> float | None:
    """Return source duration in seconds without decoding the whole file.

    ``ffprobe`` is started with ``Popen`` so cancellation (and a hard timeout)
    can terminate it instead of blocking the worker on a broken file or slow
    network share.
    """
    import wave

    if cancel_event is not None and cancel_event.is_set():
        return None

    try:
        with wave.open(str(path), "rb") as wav_file:
            frame_rate = wav_file.getframerate()
            frame_count = wav_file.getnframes()
            if frame_rate > 0 and frame_count > 0:
                return frame_count / frame_rate
    except (wave.Error, EOFError, OSError):
        pass

    ffprobe_exe = find_ffprobe_executable(ffmpeg_exe)
    if not ffprobe_exe:
        return None
    try:
        proc = subprocess.Popen(
            [
                ffprobe_exe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except OSError:
        return None

    deadline = time.monotonic() + 20.0
    stdout_text = ""
    try:
        while True:
            try:
                stdout_text, _ = proc.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                cancelled = cancel_event is not None and cancel_event.is_set()
                if cancelled or time.monotonic() >= deadline:
                    with contextlib.suppress(OSError):
                        proc.kill()
                    with contextlib.suppress(Exception):
                        proc.communicate(timeout=1.0)
                    return None
        if proc.returncode == 0:
            duration = float(stdout_text.strip())
            if duration > 0:
                return duration
    except (OSError, ValueError, subprocess.SubprocessError):
        with contextlib.suppress(Exception):
            proc.kill()
    return None


def build_audio_filter_chain(
    options: ConversionOptions, *, apply_filters: bool = True
) -> str:
    """Return the ffmpeg ``-af`` filter chain used for the lossy output.

    ``apply_filters=False`` is useful for an unprocessed lossless archive:
    channel selection is still honoured, but speech cleanup is skipped.
    """
    filters: list[str] = []
    if options.left_channel_only:
        # XR16 stereo recordings often carry the only usable mic on the left
        # channel. Plain -ac 1 would average L+R and lose 6 dB.
        filters.append("pan=mono|c0=c0")
    if apply_filters and options.audio_filter.strip():
        filters.append(options.audio_filter.strip())
    return ",".join(filters)


def build_ffmpeg_command(
    wav_path: Path, output_target: Path, options: ConversionOptions
) -> list[str]:
    fmt = options.format_spec
    cmd = [
        options.ffmpeg_exe,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-nostats",
        "-progress",
        "pipe:1",
        "-y",
        "-i",
        str(wav_path),
        "-vn",
        "-map",
        "0:a:0",
        "-map_metadata",
        "0",
    ]
    if fmt.format_id == "mp3":
        cmd.extend(["-id3v2_version", "3"])
    filters = build_audio_filter_chain(options)
    if filters:
        cmd.extend(["-af", filters])
    if options.left_channel_only:
        cmd.extend(["-ac", "1"])
    elif options.channels in (1, 2):
        cmd.extend(["-ac", str(options.channels)])
    if options.sample_rate in ("32000", "44100", "48000"):
        cmd.extend(["-ar", options.sample_rate])

    cmd.extend(["-codec:a", fmt.encoder])
    if fmt.format_id in ("mp3", "ogg"):
        cmd.extend(["-q:a", options.quality])
    elif fmt.format_id in ("opus", "m4a"):
        cmd.extend(["-b:a", f"{options.quality}k"])
    elif fmt.format_id == "flac":
        cmd.extend(["-compression_level", options.quality])

    muxer = {"mp3": "mp3", "opus": "ogg", "m4a": "ipod", "ogg": "ogg", "flac": "flac"}
    cmd.extend(["-f", muxer.get(fmt.format_id, fmt.format_id), str(output_target)])
    return cmd


def build_archive_command(
    source_path: Path,
    output_target: Path,
    options: ConversionOptions,
    *,
    apply_filters: bool = False,
) -> list[str]:
    """Build a lossless FLAC archive command.

    By default the archive is a bit-identical source master: no speech
    filters, no channel or sample-rate changes.  ``apply_filters=True`` is
    available for users who prefer a processed master.
    """
    cmd = [
        options.ffmpeg_exe,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-nostats",
        "-progress",
        "pipe:1",
        "-y",
        "-i",
        str(source_path),
        "-vn",
        "-map",
        "0:a:0",
        "-map_metadata",
        "0",
    ]
    filters = build_audio_filter_chain(options, apply_filters=apply_filters)
    if filters:
        cmd.extend(["-af", filters])
    if apply_filters:
        if options.left_channel_only:
            cmd.extend(["-ac", "1"])
        elif options.channels in (1, 2):
            cmd.extend(["-ac", str(options.channels)])
        if options.sample_rate in ("32000", "44100", "48000"):
            cmd.extend(["-ar", options.sample_rate])
    cmd.extend(
        [
            "-codec:a",
            "flac",
            "-compression_level",
            str(options.flac_compression),
            "-f",
            "flac",
            str(output_target),
        ]
    )
    return cmd


def run_ffmpeg_cancellable(
    cmd: list[str],
    creation_flags: int,
    cancel_event: threading.Event,
    total_duration: float | None = None,
    progress_callback: Callable[[float], None] | None = None,
) -> tuple[int, str, bool]:
    """Run ffmpeg with Popen so cancellation and live progress work during encodes."""
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=creation_flags,
    )

    stderr_chunks: list[str] = []

    def _drain_stderr() -> None:
        if proc.stderr is None:
            return
        try:
            for line in proc.stderr:
                stderr_chunks.append(line)
        except Exception:
            pass

    def _stream_progress() -> None:
        if proc.stdout is None:
            return
        last_fraction = -1.0
        try:
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                if progress_callback is None:
                    continue
                if line == "progress=end":
                    progress_callback(1.0)
                    continue
                if total_duration is None or total_duration <= 0:
                    continue
                if line.startswith(("out_time_us=", "out_time_ms=")):
                    try:
                        micros = int(line.partition("=")[2])
                    except ValueError:
                        continue
                    fraction = max(
                        0.0, min(1.0, micros / (total_duration * 1_000_000.0))
                    )
                    if fraction - last_fraction >= 0.005 or fraction >= 1.0:
                        last_fraction = fraction
                        progress_callback(fraction)
        except Exception:
            pass

    stderr_reader = threading.Thread(target=_drain_stderr, daemon=True)
    progress_reader = threading.Thread(target=_stream_progress, daemon=True)
    stderr_reader.start()
    progress_reader.start()

    cancelled = False
    try:
        while proc.poll() is None:
            if cancel_event.wait(0.15):
                cancelled = True
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                break

        stderr_reader.join(timeout=2.0)
        progress_reader.join(timeout=2.0)
    finally:
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()
    returncode = proc.returncode if proc.returncode is not None else -1
    stderr_text = "".join(stderr_chunks).strip()
    return returncode, stderr_text, cancelled


def extract_pcm_wav_16k_mono(
    audio_path: Path,
    target_wav: Path,
    ffmpeg_exe: str = "ffmpeg",
    cancel_event: threading.Event | None = None,
) -> tuple[bool, str]:
    """Decode any audio file into a 16 kHz mono 16-bit PCM WAV for whisper.cpp."""
    cmd = [
        ffmpeg_exe,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-i",
        str(audio_path),
        "-ar",
        "16000",
        "-ac",
        "1",
        "-c:a",
        "pcm_s16le",
        str(target_wav),
    ]
    creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    evt = cancel_event or threading.Event()
    rc, stderr_text, cancelled = run_ffmpeg_cancellable(
        cmd, creation_flags, evt, total_duration=None, progress_callback=None
    )
    if cancelled:
        return False, "Cancelled"
    if rc != 0 or not target_wav.is_file():
        return False, stderr_text or f"ffmpeg exited with code {rc}"
    return True, ""
