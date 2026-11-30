"""Shared lossless-archive pipeline used by the converter and the Auto Namer.

For every source recording the pipeline can produce two files:

* a lightly compressed FLAC master that decodes to exactly the same PCM as the
  source (unless the user explicitly asks for a filtered archive), and
* the normal lossy output (MP3/Opus/M4A/OGG).

The source WAV is only removed once *both* files have been verified.  A failed
or cancelled verification always keeps the source.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import os
from pathlib import Path
import subprocess
import threading

from chapelsound.ffmpeg_runner import (
    build_archive_command,
    run_ffmpeg_cancellable,
)
from chapelsound.fs_utils import compute_sha256_cancellable
from chapelsound.metadata import write_audio_metadata
from chapelsound.models import AudioMetadata, ConversionOptions
from chapelsound.verify import verify_lossless, verify_lossy

ARCHIVE_STATE_OK = "ok"
ARCHIVE_STATE_DISABLED = "disabled"
ARCHIVE_STATE_ENCODE_FAILED = "encode_failed"
ARCHIVE_STATE_LOSSLESS_FAILED = "lossless_failed"
ARCHIVE_STATE_LOSSY_FAILED = "lossy_failed"
ARCHIVE_STATE_CANCELLED = "cancelled"
ARCHIVE_STATE_SOURCE_KEPT = "source_kept"


@dataclass(frozen=True)
class ArchiveResult:
    """Outcome of the dual-output archive step for one source file."""

    requested: bool
    ok: bool
    state: str
    flac_path: Path | None = None
    flac_size: int = 0
    flac_checksum: str = ""
    lossless_verified: bool = False
    lossy_verified: bool = False
    source_deleted: bool = False
    reason: str = ""

    @property
    def notes(self) -> str:
        if self.state == ARCHIVE_STATE_DISABLED:
            return "FLAC archive disabled"
        if self.state == ARCHIVE_STATE_OK:
            extra = "source WAV deleted after verification" if self.source_deleted else "source kept"
            return f"FLAC verified; {extra}"
        if self.state == ARCHIVE_STATE_SOURCE_KEPT:
            return f"FLAC verified; source kept ({self.reason})" if self.reason else "FLAC verified; source kept"
        return self.reason or self.state.replace("_", " ")


def _safe_checksum(path: Path, cancel_event: threading.Event | None) -> str:
    try:
        return compute_sha256_cancellable(path, cancel_event) or ""
    except OSError:
        return ""


def run_archive(
    source_path: Path,
    lossy_path: Path,
    flac_path: Path,
    options: ConversionOptions,
    *,
    logger: logging.Logger | None = None,
    cancel_event: threading.Event | None = None,
    metadata: AudioMetadata | None = None,
    check_lossy: bool = True,
    delete_source: bool = False,
) -> ArchiveResult:
    """Encode, verify and (optionally) remove the source WAV.

    ``delete_source`` should already encode the caller's safety decision; this
    function additionally refuses to delete anything that is not a ``.wav``.
    """
    if not options.keep_flac:
        return ArchiveResult(
            requested=False,
            ok=True,
            state=ARCHIVE_STATE_DISABLED,
        )

    evt = cancel_event or threading.Event()
    source_suffix = source_path.suffix.lower()
    flac_path = flac_path.resolve()

    # A FLAC source is already the archive.  It only needs lossy verification.
    if source_suffix == ".flac" and flac_path == source_path.resolve():
        flac_size = source_path.stat().st_size
        flac_sum = _safe_checksum(source_path, evt)
        lossy_ok = True
        reason = ""
        if check_lossy:
            result = verify_lossy(
                source_path, lossy_path, options, options.ffmpeg_exe, evt
            )
            lossy_ok = result.ok
            reason = result.reason
        state = ARCHIVE_STATE_OK if lossy_ok else ARCHIVE_STATE_LOSSY_FAILED
        return ArchiveResult(
            requested=True,
            ok=lossy_ok,
            state=state,
            flac_path=source_path,
            flac_size=flac_size,
            flac_checksum=flac_sum,
            lossless_verified=True,
            lossy_verified=lossy_ok,
            source_deleted=False,
            reason=reason,
        )

    if evt.is_set():
        return ArchiveResult(True, False, ARCHIVE_STATE_CANCELLED, reason="Cancelled")

    flac_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_flac = flac_path.with_name(
        f".{flac_path.stem}.{os.getpid()}_{threading.get_ident()}.tmp.flac"
    )
    cmd = build_archive_command(
        source_path,
        tmp_flac,
        options,
        apply_filters=options.archive_apply_filters,
    )
    creation_flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    if logger:
        logger.info("Encoding FLAC archive: %s -> %s", source_path.name, flac_path)

    try:
        returncode, stderr_text, was_cancelled = run_ffmpeg_cancellable(
            cmd,
            creation_flags,
            evt,
            total_duration=None,
            progress_callback=None,
        )
        if was_cancelled or evt.is_set():
            return ArchiveResult(
                True, False, ARCHIVE_STATE_CANCELLED, reason="Cancelled"
            )
        if returncode != 0 or not tmp_flac.is_file() or tmp_flac.stat().st_size <= 0:
            reason = (stderr_text or f"ffmpeg exited with code {returncode}").splitlines()[-1]
            if logger:
                logger.error("FLAC archive encode failed for %s: %s", source_path, reason)
            return ArchiveResult(
                True, False, ARCHIVE_STATE_ENCODE_FAILED, reason=reason
            )

        lossless = verify_lossless(
            source_path, tmp_flac, options.ffmpeg_exe, evt
        )
        if not lossless.ok:
            if logger:
                logger.error(
                    "FLAC verification failed for %s: %s", source_path, lossless.reason
                )
            return ArchiveResult(
                True,
                False,
                ARCHIVE_STATE_LOSSLESS_FAILED,
                flac_path=tmp_flac,
                reason=lossless.reason,
            )

        lossy_ok = True
        lossy_reason = ""
        if check_lossy:
            lossy = verify_lossy(
                source_path, lossy_path, options, options.ffmpeg_exe, evt
            )
            lossy_ok = lossy.ok
            lossy_reason = lossy.reason
            if not lossy_ok:
                if logger:
                    logger.error(
                        "Lossy verification failed for %s: %s",
                        source_path,
                        lossy_reason,
                    )
                return ArchiveResult(
                    True,
                    False,
                    ARCHIVE_STATE_LOSSY_FAILED,
                    flac_path=tmp_flac,
                    lossless_verified=True,
                    reason=lossy_reason,
                )

        if metadata is not None:
            try:
                write_audio_metadata(tmp_flac, metadata)
            except Exception as exc:  # tagging must never invalidate the audio
                if logger:
                    logger.warning("FLAC tag write failed for %s: %s", flac_path, exc)

        tmp_flac.replace(flac_path)

        source_deleted = False
        deletion_note = ""
        if delete_source:
            if source_suffix != ".wav":
                deletion_note = "source is not a WAV; kept"
            else:
                try:
                    source_path.unlink()
                    source_deleted = True
                    if logger:
                        logger.info(
                            "Deleted source WAV after verified archive: %s",
                            source_path,
                        )
                except OSError as exc:
                    deletion_note = f"could not delete source: {exc}"
                    if logger:
                        logger.warning(
                            "Could not delete verified source %s: %s",
                            source_path,
                            exc,
                        )

        flac_size = flac_path.stat().st_size
        flac_sum = _safe_checksum(flac_path, evt)
        state = (
            ARCHIVE_STATE_OK
            if (source_deleted or not delete_source)
            else ARCHIVE_STATE_SOURCE_KEPT
        )
        return ArchiveResult(
            requested=True,
            ok=True,
            state=state,
            flac_path=flac_path,
            flac_size=flac_size,
            flac_checksum=flac_sum,
            lossless_verified=True,
            lossy_verified=lossy_ok,
            source_deleted=source_deleted,
            reason=deletion_note,
        )
    finally:
        try:
            if tmp_flac.exists() and tmp_flac != flac_path:
                tmp_flac.unlink()
        except OSError:
            pass
