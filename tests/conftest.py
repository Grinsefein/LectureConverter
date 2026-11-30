"""Shared test helpers (compatible with both unittest and pytest)."""

from __future__ import annotations

import logging
import os
from pathlib import Path
import struct
import sys
import wave
import zlib


def make_test_logger(name: str = "chapelsound_test") -> logging.Logger:
    logger = logging.getLogger(name)
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    return logger


def create_test_wav(
    path: Path,
    duration_sec: float = 0.1,
    sample_rate: int = 16000,
    amplitude: int = 500,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n_frames = max(1, int(duration_sec * sample_rate))
    sample = struct.pack("<h", amplitude)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(sample * n_frames)
    return path


def minimal_mp3_bytes(frames: int = 6) -> bytes:
    # MPEG1 Layer3, 128 kbps, 44100 Hz, mono -> 417 bytes/frame
    frame = bytes([0xFF, 0xFB, 0x90, 0xC4]) + (b"\x00" * 413)
    return frame * frames


def create_minimal_mp3(path: Path, frames: int = 6) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(minimal_mp3_bytes(frames))
    return path


def create_minimal_png(path: Path) -> Path:
    """Create a valid 1x1 RGB PNG image for APIC cover art tests."""
    def _chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\x00\x00")
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png_bytes)
    return path


def create_fake_ffmpeg(directory: Path, *, mode: str = "success") -> Path:
    """Create a cross-platform fake ffmpeg executable for testing."""
    directory.mkdir(parents=True, exist_ok=True)
    py_script = directory / f"fake_ffmpeg_{mode}.py"
    mp3_hex = minimal_mp3_bytes(4).hex()
    py_script.write_text(
        f"""import pathlib, sys, time
args = sys.argv[1:]
mode = {mode!r}
if mode == "sleep":
    time.sleep(10)
    sys.exit(0)
if mode == "fail":
    sys.stderr.write("fake ffmpeg intentional failure\\n")
    sys.exit(1)
out_path = pathlib.Path(args[-1])
out_path.parent.mkdir(parents=True, exist_ok=True)
out_path.write_bytes(bytes.fromhex({mp3_hex!r}))
sys.stdout.write("out_time_us=50000\\nprogress=end\\n")
sys.stdout.flush()
sys.exit(0)
""",
        encoding="utf-8",
    )
    if os.name == "nt":
        wrapper = directory / f"ffmpeg_{mode}.bat"
        wrapper.write_text(
            f'@echo off\n"{sys.executable}" "{py_script}" %*\n', encoding="utf-8"
        )
    else:
        wrapper = directory / f"ffmpeg_{mode}"
        wrapper.write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "{py_script}" "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
    return wrapper


def create_fake_whisper_cli(directory: Path, *, mode: str = "success") -> Path:
    """Create a cross-platform fake whisper-cli executable for testing."""
    directory.mkdir(parents=True, exist_ok=True)
    py_script = directory / f"fake_whisper_{mode}.py"
    py_script.write_text(
        f"""import pathlib, sys, time
args = sys.argv[1:]
mode = {mode!r}
if mode == "sleep":
    time.sleep(10)
    sys.exit(0)
if mode == "fail":
    sys.stderr.write("fake whisper failure\\n")
    sys.exit(2)
out_prefix = None
for i, a in enumerate(args):
    if a == "-of" and i + 1 < len(args):
        out_prefix = pathlib.Path(args[i + 1])
if out_prefix is not None:
    srt = out_prefix.with_suffix(".srt")
    srt.write_text(
        "1\\n00:00:00,000 --> 00:00:02,500\\nGrace and peace to you.\\n\\n"
        "2\\n00:00:02,500 --> 00:00:05,000\\nWelcome to today's lecture.\\n",
        encoding="utf-8",
    )
sys.exit(0)
""",
        encoding="utf-8",
    )
    if os.name == "nt":
        wrapper = directory / f"whisper_cli_{mode}.bat"
        wrapper.write_text(
            f'@echo off\n"{sys.executable}" "{py_script}" %*\n', encoding="utf-8"
        )
    else:
        wrapper = directory / f"whisper_cli_{mode}"
        wrapper.write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "{py_script}" "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
    return wrapper
