"""Low-RAM, strictly sequential, cancellable speech transcription and MP3 embedding."""

from __future__ import annotations

from dataclasses import dataclass
import contextlib
import logging
import os
from pathlib import Path
import queue
import shutil
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
import uuid

from chapelsound.config import APP_DIR
from chapelsound.db import LectureIndexDB
from chapelsound.ffmpeg_runner import extract_pcm_wav_16k_mono, run_ffmpeg_cancellable
from chapelsound.metadata import (
    apply_metadata_to_file_and_sync_db,
    export_transcript_to_srt,
    parse_srt_to_text_and_segments,
    read_audio_metadata,
)
from chapelsound.models import TranscriptionOptions


MAX_OPENAI_BYTES = 24 * 1024 * 1024  # Safe margin under 25 MB limit


@dataclass(frozen=True)
class TranscriptionResult:
    text: str
    segments: list[tuple[str, int]]  # (text, start_ms)
    srt_text: str


def find_whisper_cli_executable(configured: str = "") -> str | None:
    """Locate whisper.cpp CLI (whisper-cli / whisper / main)."""
    if configured.strip():
        cand = Path(configured.strip()).expanduser()
        if cand.is_file():
            return str(cand)
        found = shutil.which(configured.strip())
        if found:
            return found

    names = (
        ("whisper-cli.exe", "whisper.exe", "main.exe")
        if os.name == "nt"
        else ("whisper-cli", "whisper", "main")
    )
    for name in names:
        for folder in (APP_DIR / "bin", APP_DIR):
            cand = folder / name
            if cand.is_file():
                return str(cand)
    for name in ("whisper-cli", "whisper"):
        found = shutil.which(name)
        if found:
            return found
    return None


def find_whisper_model_file(
    model_name: str = "tiny", configured: str = ""
) -> Path | None:
    """Locate a GGML/GGUF whisper.cpp model file for the requested tier."""
    if configured.strip():
        cand = Path(configured.strip()).expanduser()
        if cand.is_file():
            return cand

    search_dirs = [
        APP_DIR / "models",
        Path.home() / ".local" / "share" / "whisper-cpp",
        Path.home() / ".cache" / "whisper",
    ]
    filenames = (
        f"ggml-{model_name}.bin",
        f"ggml-{model_name}.en.bin",
        f"{model_name}.bin",
    )
    for folder in search_dirs:
        if not folder.is_dir():
            continue
        for fname in filenames:
            cand = folder / fname
            if cand.is_file():
                return cand
    return None


class TranscriptionProvider:
    """Base interface for sequential, cancellable transcription backends."""

    def transcribe(
        self,
        audio_path: Path,
        options: TranscriptionOptions,
        cancel_event: threading.Event,
        ffmpeg_exe: str = "ffmpeg",
    ) -> TranscriptionResult:
        raise NotImplementedError


class WhisperCppCliProvider(TranscriptionProvider):
    """Runs whisper.cpp CLI (`whisper-cli`) against a temporary 16 kHz mono WAV."""

    def transcribe(
        self,
        audio_path: Path,
        options: TranscriptionOptions,
        cancel_event: threading.Event,
        ffmpeg_exe: str = "ffmpeg",
    ) -> TranscriptionResult:
        exe = find_whisper_cli_executable(options.whisper_cli_exe)
        if not exe:
            raise FileNotFoundError(
                "whisper.cpp CLI ('whisper-cli') was not found on PATH or in bin/."
            )
        model_path = find_whisper_model_file(options.model_name, options.model_path)
        if model_path is None:
            raise FileNotFoundError(
                f"whisper.cpp model for '{options.model_name}' not found. "
                "Place ggml-tiny.bin or ggml-base.bin in models/ or browse for it."
            )

        with tempfile.TemporaryDirectory(prefix="chapelsound_tr_") as tmp_dir_str:
            tmp_dir = Path(tmp_dir_str)
            pcm_wav = tmp_dir / "input_16k.wav"
            ok, err = extract_pcm_wav_16k_mono(
                audio_path, pcm_wav, ffmpeg_exe=ffmpeg_exe, cancel_event=cancel_event
            )
            if not ok:
                raise RuntimeError(f"Failed preparing 16 kHz WAV: {err}")

            out_prefix = tmp_dir / "transcript"
            cmd = [
                exe,
                "-m",
                str(model_path),
                "-f",
                str(pcm_wav),
                "-osrt",
                "-of",
                str(out_prefix),
            ]
            lang = options.language.strip()
            if lang and lang != "auto":
                cmd.extend(["-l", lang])

            creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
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

            try:
                while proc.poll() is None:
                    if cancel_event.wait(0.2):
                        with contextlib.suppress(OSError):
                            proc.terminate()
                            proc.wait(timeout=2.0)
                        if proc.poll() is None:
                            with contextlib.suppress(OSError):
                                proc.kill()
                                proc.wait()
                        raise RuntimeError("Transcription cancelled")

                stdout_text, stderr_text = proc.communicate()
            finally:
                for stream in (proc.stdout, proc.stderr):
                    if stream is not None:
                        with contextlib.suppress(OSError):
                            stream.close()
            if proc.returncode != 0:
                detail = (stderr_text or stdout_text or "").strip()
                raise RuntimeError(
                    f"whisper-cli exited with code {proc.returncode}: {detail}"
                )

            srt_file = out_prefix.with_suffix(".srt")
            txt_file = out_prefix.with_suffix(".txt")
            if srt_file.is_file():
                srt_text = srt_file.read_text(encoding="utf-8", errors="replace")
                plain, segments = parse_srt_to_text_and_segments(srt_text)
                return TranscriptionResult(
                    text=plain, segments=segments, srt_text=srt_text
                )
            if txt_file.is_file():
                plain = txt_file.read_text(encoding="utf-8", errors="replace").strip()
                return TranscriptionResult(
                    text=plain,
                    segments=[],
                    srt_text=export_transcript_to_srt(plain),
                )
            plain = (stdout_text or "").strip()
            return TranscriptionResult(
                text=plain,
                segments=[],
                srt_text=export_transcript_to_srt(plain),
            )


class FasterWhisperProvider(TranscriptionProvider):
    """Optional in-process int8 CPU transcription via faster-whisper (~400 MB RAM)."""

    def transcribe(
        self,
        audio_path: Path,
        options: TranscriptionOptions,
        cancel_event: threading.Event,
        ffmpeg_exe: str = "ffmpeg",
    ) -> TranscriptionResult:
        try:
            from faster_whisper import WhisperModel  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "faster-whisper is not installed. Install with: pip install 'chapelsound[transcribe]'"
            ) from exc

        model_ref = options.model_path.strip() or options.model_name
        model = WhisperModel(model_ref, device="cpu", compute_type="int8")
        lang = options.language.strip()
        segments_iter, _info = model.transcribe(
            str(audio_path),
            language=(None if not lang or lang == "auto" else lang),
            vad_filter=True,
        )
        lines: list[str] = []
        sylt: list[tuple[str, int]] = []
        for seg in segments_iter:
            if cancel_event.is_set():
                raise RuntimeError("Transcription cancelled")
            txt = str(getattr(seg, "text", "") or "").strip()
            if txt:
                start_ms = max(0, int(float(getattr(seg, "start", 0.0)) * 1000))
                lines.append(txt)
                sylt.append((txt, start_ms))
        plain = "\n".join(lines)
        return TranscriptionResult(
            text=plain,
            segments=sylt,
            srt_text=export_transcript_to_srt(plain, sylt),
        )


class OpenAICompatibleProvider(TranscriptionProvider):
    """Opt-in remote OpenAI-compatible `/audio/transcriptions` client."""

    @staticmethod
    def _post_multipart(
        url: str,
        api_key: str,
        file_path: Path,
        fields: dict[str, str],
    ) -> str:
        boundary = f"----ChapelSoundBoundary{uuid.uuid4().hex}"
        chunks: list[bytes] = []
        for key, value in fields.items():
            chunks.append(
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
                    f"{value}\r\n"
                ).encode("utf-8")
            )
        file_bytes = file_path.read_bytes()
        chunks.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="file"; filename="{file_path.name}"\r\n'
                "Content-Type: application/octet-stream\r\n\r\n"
            ).encode("utf-8")
        )
        chunks.append(file_bytes)
        chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(chunks)

        req = urllib.request.Request(url, data=body, method="POST")
        req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
        if api_key.strip():
            req.add_header("Authorization", f"Bearer {api_key.strip()}")

        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"Transcription API HTTP {exc.code}: {err_body[:400]}"
            ) from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Transcription API request failed: {exc}") from exc

    def _split_into_upload_chunks(
        self,
        audio_path: Path,
        tmp_dir: Path,
        ffmpeg_exe: str,
        cancel_event: threading.Event,
    ) -> list[tuple[Path, int]]:
        """Re-encode large audio into <=1200s 48 kbps mono MP3 chunks under 24 MB."""
        pattern = tmp_dir / "chunk_%03d.mp3"
        segment_sec = 1200
        cmd = [
            ffmpeg_exe,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-y",
            "-i",
            str(audio_path),
            "-ac",
            "1",
            "-ar",
            "16000",
            "-b:a",
            "48k",
            "-f",
            "segment",
            "-segment_time",
            str(segment_sec),
            str(pattern),
        ]
        creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        rc, stderr_text, cancelled = run_ffmpeg_cancellable(
            cmd, creation_flags, cancel_event
        )
        if cancelled:
            raise RuntimeError("Transcription cancelled")
        if rc != 0:
            raise RuntimeError(f"Failed splitting audio for upload: {stderr_text}")
        chunks = sorted(tmp_dir.glob("chunk_*.mp3"))
        if not chunks:
            raise RuntimeError("Audio chunking produced no output files.")
        return [(p, idx * segment_sec * 1000) for idx, p in enumerate(chunks)]

    def transcribe(
        self,
        audio_path: Path,
        options: TranscriptionOptions,
        cancel_event: threading.Event,
        ffmpeg_exe: str = "ffmpeg",
    ) -> TranscriptionResult:
        base_url = options.api_base_url.strip().rstrip("/")
        if not base_url:
            raise ValueError("Transcription API base URL is empty.")
        endpoint = f"{base_url}/audio/transcriptions"
        fields = {
            "model": options.api_model.strip() or "whisper-1",
            "response_format": "srt",
        }
        lang = options.language.strip()
        if lang and lang != "auto":
            fields["language"] = lang

        size_bytes = audio_path.stat().st_size
        if size_bytes <= MAX_OPENAI_BYTES:
            srt_text = self._post_multipart(endpoint, options.api_key, audio_path, fields)
            plain, segments = parse_srt_to_text_and_segments(srt_text)
            return TranscriptionResult(text=plain, segments=segments, srt_text=srt_text)

        with tempfile.TemporaryDirectory(prefix="chapelsound_api_") as tmp_dir_str:
            chunk_list = self._split_into_upload_chunks(
                audio_path, Path(tmp_dir_str), ffmpeg_exe, cancel_event
            )
            all_lines: list[str] = []
            all_segments: list[tuple[str, int]] = []
            for chunk_path, offset_ms in chunk_list:
                if cancel_event.is_set():
                    raise RuntimeError("Transcription cancelled")
                srt_part = self._post_multipart(
                    endpoint, options.api_key, chunk_path, fields
                )
                plain_part, seg_part = parse_srt_to_text_and_segments(srt_part)
                if plain_part:
                    all_lines.append(plain_part)
                for text_seg, start_ms in seg_part:
                    all_segments.append((text_seg, start_ms + offset_ms))
            plain = "\n".join(all_lines)
            return TranscriptionResult(
                text=plain,
                segments=all_segments,
                srt_text=export_transcript_to_srt(plain, all_segments),
            )


def get_transcription_provider(backend: str) -> TranscriptionProvider:
    if backend == "whisper_cpp":
        return WhisperCppCliProvider()
    if backend == "faster_whisper":
        return FasterWhisperProvider()
    if backend == "openai_api":
        return OpenAICompatibleProvider()
    raise ValueError(f"Unsupported transcription backend: {backend}")


def transcribe_and_embed(
    audio_path: Path,
    options: TranscriptionOptions,
    db: LectureIndexDB | None = None,
    *,
    cancel_event: threading.Event | None = None,
    ffmpeg_exe: str = "ffmpeg",
    target_mp3_path: Path | None = None,
) -> TranscriptionResult:
    """Transcribe ``audio_path`` sequentially, embed USLT/SYLT, and sync SQLite."""
    evt = cancel_event or threading.Event()
    provider = get_transcription_provider(options.backend)
    result = provider.transcribe(audio_path, options, evt, ffmpeg_exe=ffmpeg_exe)

    dest = target_mp3_path or audio_path
    if options.export_srt:
        dest.with_suffix(".srt").write_text(result.srt_text, encoding="utf-8")
    if options.export_txt:
        dest.with_suffix(".txt").write_text(result.text + "\n", encoding="utf-8")

    if options.embed_in_mp3 and dest.is_file():
        meta = read_audio_metadata(dest)
        meta.transcript = result.text
        meta.synced_lyrics = list(result.segments)
        apply_metadata_to_file_and_sync_db(
            dest,
            meta,
            db=db,
            fields_to_write={"transcript", "synced_lyrics"},
        )
    return result


def run_transcription_job(
    audio_paths: list[Path],
    options: TranscriptionOptions,
    db: LectureIndexDB,
    logger: logging.Logger,
    ui_queue: queue.Queue[tuple],
    cancel_event: threading.Event,
    ffmpeg_exe: str = "ffmpeg",
) -> dict[str, int]:
    """Run strictly sequential (1-worker) transcription across selected files."""
    stats = {"total": len(audio_paths), "succeeded": 0, "failed": 0}
    total = max(len(audio_paths), 1)
    ui_queue.put(("init_progress", len(audio_paths)))
    logger.info(
        "=== Transcription started | backend=%s | model=%s | files=%d ===",
        options.backend,
        options.model_name,
        len(audio_paths),
    )

    try:
        for idx, audio_path in enumerate(audio_paths, start=1):
            if cancel_event.is_set():
                break
            ui_queue.put(("current", f"Transcribing [{idx}/{stats['total']}] {audio_path.name}"))
            try:
                res = transcribe_and_embed(
                    audio_path,
                    options,
                    db=db,
                    cancel_event=cancel_event,
                    ffmpeg_exe=ffmpeg_exe,
                )
                stats["succeeded"] += 1
                logger.info(
                    "Transcribed %s (%d chars, %d segments)",
                    audio_path.name,
                    len(res.text),
                    len(res.segments),
                )
            except Exception as exc:
                if cancel_event.is_set():
                    logger.warning("Transcription cancelled on %s", audio_path.name)
                    break
                stats["failed"] += 1
                logger.error("Transcription failed for %s: %s", audio_path.name, exc)
            ui_queue.put(("scan_progress", idx / total))
    finally:
        logger.info(
            "=== Transcription finished | total=%d succeeded=%d failed=%d ===",
            stats["total"],
            stats["succeeded"],
            stats["failed"],
        )
        ui_queue.put(("transcribe_done", dict(stats)))

    return stats
