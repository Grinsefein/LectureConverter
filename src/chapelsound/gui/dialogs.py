"""Secondary dialogs: Lecture Details, Naming, FFmpeg Help, Completion, Transcription."""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from chapelsound.config import (
    OUTPUT_FORMATS,
    PRESET_BY_ID,
    TRANSCRIPTION_BACKENDS,
    TRANSCRIPTION_MODELS,
)
from chapelsound.fs_utils import (
    format_bytes,
    format_file_state_label,
    format_timestamp_display,
)
from chapelsound.metadata import read_audio_metadata
from chapelsound.models import TranscriptionOptions


class LectureDetailsDialog(tk.Toplevel):
    """Inspect SQLite index fields and embedded Mutagen ID3/audio tags for one lecture."""

    def __init__(
        self,
        parent: tk.Tk,
        record: dict[str, object],
        on_open_folder: Callable[[Path], None],
        on_reveal_file: Callable[[Path], None],
        on_edit_metadata: Callable[[dict[str, object]], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.title(f"Lecture Details — {record['rel_key']}")
        self.geometry("780x600")
        self.minsize(620, 460)
        self.transient(parent)

        container = ttk.Frame(self, padding=12)
        container.pack(fill=tk.BOTH, expand=True)
        container.columnconfigure(1, weight=1)

        wav_path = Path(str(record["wav_path"]))
        mp3_path = Path(str(record["mp3_path"]))

        embedded_summary = "(Output file not on disk)"
        if mp3_path.is_file():
            try:
                meta = read_audio_metadata(mp3_path)
                meta_parts = []
                if meta.title:
                    meta_parts.append(f"Title: {meta.title}")
                if meta.speaker:
                    meta_parts.append(f"Speaker: {meta.speaker}")
                if meta.album:
                    meta_parts.append(f"Album/Series: {meta.album}")
                if meta.term:
                    meta_parts.append(f"Term: {meta.term}")
                if meta.datetime_str:
                    meta_parts.append(f"Date: {meta.datetime_str}")
                if meta.genre:
                    meta_parts.append(f"Genre: {meta.genre}")
                if meta.lecture_hour:
                    meta_parts.append(f"Hour: {meta.lecture_hour}")
                if meta.chapters:
                    meta_parts.append(f"Chapters: {len(meta.chapters)}")
                if meta.transcript.strip():
                    meta_parts.append(f"Transcript: {len(meta.transcript)} chars")
                if meta.cover_art_info:
                    meta_parts.append(f"Cover: {meta.cover_art_info}")
                embedded_summary = " | ".join(meta_parts) if meta_parts else "(No embedded tags)"
            except Exception as exc:
                embedded_summary = f"(Could not read tags: {exc})"

        fields = [
            ("Relative Path:", str(record.get("rel_key") or "")),
            ("Source WAV:", str(record.get("wav_path") or "")),
            ("Output Audio:", str(record.get("mp3_path") or "")),
            ("Previous WAV:", str(record.get("previous_wav_path") or "(None)")),
            ("Linked Old MP3:", str(record.get("old_mp3_path") or "(None)")),
            (
                "Sizes:",
                f"WAV: {format_bytes(record.get('wav_size'))}  |  "
                f"Output: {format_bytes(record.get('mp3_size'))}",
            ),
            (
                "Source SHA-256:",
                str(record.get("wav_checksum") or "(Not computed / cloud-only)"),
            ),
            (
                "Output SHA-256:",
                str(record.get("mp3_checksum") or "(Not computed)"),
            ),
            (
                "Status / State:",
                f"{str(record.get('status') or '').upper()}  |  "
                f"{format_file_state_label(str(record.get('file_state') or ''))}  |  "
                f"Availability: {str(record.get('availability') or 'local').upper()}",
            ),
            (
                "Preset / Profile:",
                f"{record.get('preset_name') or '-'}  ({record.get('encode_profile') or '-'})",
            ),
            ("Embedded Tags:", embedded_summary),
            ("Updated:", format_timestamp_display(str(record.get("updated_at") or ""))),
        ]

        for row_idx, (label, val) in enumerate(fields):
            ttk.Label(container, text=label, width=16).grid(
                row=row_idx, column=0, sticky=tk.W, pady=2
            )
            entry = ttk.Entry(container)
            entry.insert(0, val)
            entry.configure(state="readonly")
            entry.grid(row=row_idx, column=1, sticky="ew", pady=2)

        notes_row = len(fields)
        container.rowconfigure(notes_row, weight=1)
        ttk.Label(container, text="Notes / Error:").grid(
            row=notes_row, column=0, sticky="nw", pady=(8, 0)
        )
        err_frame = ttk.Frame(container)
        err_frame.grid(row=notes_row, column=1, sticky="nsew", pady=(8, 0))
        err_frame.columnconfigure(0, weight=1)
        err_frame.rowconfigure(0, weight=1)

        notes_str = str(record.get("notes") or "")
        err_str = str(record.get("last_error") or "")
        combined = "\n\n".join(part for part in (notes_str, err_str) if part) or "(None)"

        err_text = tk.Text(err_frame, wrap=tk.WORD, height=6)
        err_text.insert("1.0", combined)
        err_text.configure(state=tk.DISABLED)
        err_scroll = ttk.Scrollbar(err_frame, orient=tk.VERTICAL, command=err_text.yview)
        err_text.configure(yscrollcommand=err_scroll.set)
        err_text.grid(row=0, column=0, sticky="nsew")
        err_scroll.grid(row=0, column=1, sticky="ns")

        btn_row = ttk.Frame(container)
        btn_row.grid(row=notes_row + 1, column=0, columnspan=2, sticky="ew", pady=(10, 0))

        ttk.Button(
            btn_row, text="Reveal WAV", command=lambda: on_reveal_file(wav_path)
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(
            btn_row, text="Reveal Output", command=lambda: on_reveal_file(mp3_path)
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(
            btn_row,
            text="Open Source Folder",
            command=lambda: on_open_folder(wav_path.parent),
        ).pack(side=tk.LEFT, padx=(0, 6))

        if on_edit_metadata is not None and mp3_path.is_file():
            def _edit() -> None:
                self.destroy()
                on_edit_metadata(record)

            ttk.Button(btn_row, text="Edit MP3 Tags…", command=_edit).pack(
                side=tk.LEFT, padx=(0, 6)
            )

        if record.get("wav_checksum"):
            ttk.Button(
                btn_row,
                text="Copy Source SHA-256",
                command=lambda: self._copy_text(str(record["wav_checksum"])),
            ).pack(side=tk.LEFT, padx=(0, 6))

        if err_str:
            ttk.Button(
                btn_row,
                text="Copy Error",
                command=lambda: self._copy_text(err_str),
            ).pack(side=tk.LEFT)

        ttk.Button(btn_row, text="Close", command=self.destroy).pack(side=tk.RIGHT)

    def _copy_text(self, text: str) -> None:
        self.clipboard_clear()
        self.clipboard_append(text)


class NamingDialog(tk.Toplevel):
    """Simple-mode output filename pattern dialog."""

    def __init__(
        self,
        parent: tk.Tk,
        naming_mode_var: tk.StringVar,
        naming_pattern_var: tk.StringVar,
        naming_start_var: tk.StringVar,
        naming_step_var: tk.StringVar,
        naming_digits_var: tk.StringVar,
        naming_preview_var: tk.StringVar,
        naming_note_var: tk.StringVar,
        on_changed: Callable[..., None],
        on_persist: Callable[[], None],
    ) -> None:
        super().__init__(parent)
        self.title("Output File Names")
        self.transient(parent)
        self.resizable(False, False)

        snapshot = (
            naming_mode_var.get(),
            naming_pattern_var.get(),
            naming_start_var.get(),
            naming_step_var.get(),
            naming_digits_var.get(),
        )

        body = ttk.Frame(self, padding=12)
        body.pack(fill=tk.BOTH, expand=True)

        ttk.Radiobutton(
            body,
            text="Same as source file name",
            value="source",
            variable=naming_mode_var,
            command=on_changed,
        ).pack(anchor=tk.W)
        ttk.Radiobutton(
            body,
            text="Custom pattern (use # for a running number)",
            value="custom",
            variable=naming_mode_var,
            command=on_changed,
        ).pack(anchor=tk.W, pady=(2, 8))

        pattern_row = ttk.Frame(body)
        pattern_row.pack(fill=tk.X)
        ttk.Label(pattern_row, text="Pattern:", width=10).pack(side=tk.LEFT)
        entry = ttk.Entry(pattern_row, textvariable=naming_pattern_var)
        entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        entry.bind("<KeyRelease>", on_changed)

        numbers = ttk.Frame(body)
        numbers.pack(fill=tk.X, pady=(8, 0))
        ttk.Label(numbers, text="Start at:").pack(side=tk.LEFT)
        start_spin = ttk.Spinbox(
            numbers,
            from_=0,
            to=999999,
            textvariable=naming_start_var,
            width=8,
            command=on_changed,
        )
        start_spin.pack(side=tk.LEFT, padx=(4, 12))
        ttk.Label(numbers, text="Step:").pack(side=tk.LEFT)
        step_spin = ttk.Spinbox(
            numbers,
            from_=1,
            to=10000,
            textvariable=naming_step_var,
            width=6,
            command=on_changed,
        )
        step_spin.pack(side=tk.LEFT, padx=(4, 12))
        ttk.Label(numbers, text="Digits:").pack(side=tk.LEFT)
        digits_spin = ttk.Spinbox(
            numbers,
            from_=1,
            to=8,
            textvariable=naming_digits_var,
            width=4,
            command=on_changed,
        )
        digits_spin.pack(side=tk.LEFT, padx=(4, 0))

        for spin in (start_spin, step_spin, digits_spin):
            spin.bind("<KeyRelease>", on_changed)
            spin.bind("<FocusOut>", on_changed)

        preview_row = ttk.Frame(body)
        preview_row.pack(fill=tk.X, pady=(8, 0))
        ttk.Label(preview_row, text="Preview:", width=10).pack(side=tk.LEFT)
        ttk.Entry(
            preview_row,
            textvariable=naming_preview_var,
            state="readonly",
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)

        ttk.Label(
            body,
            text="The file extension is added automatically and never renamed.",
        ).pack(anchor=tk.W, pady=(6, 0))
        ttk.Label(body, textvariable=naming_note_var, foreground="#b00020").pack(
            anchor=tk.W
        )

        buttons = ttk.Frame(body)
        buttons.pack(fill=tk.X, pady=(10, 0))

        def _ok() -> None:
            on_changed()
            on_persist()
            self.destroy()

        def _cancel() -> None:
            naming_mode_var.set(snapshot[0])
            naming_pattern_var.set(snapshot[1])
            naming_start_var.set(snapshot[2])
            naming_step_var.set(snapshot[3])
            naming_digits_var.set(snapshot[4])
            on_changed()
            on_persist()
            self.destroy()

        ttk.Button(buttons, text="Cancel", command=_cancel).pack(side=tk.RIGHT)
        ttk.Button(buttons, text="OK", command=_ok).pack(side=tk.RIGHT, padx=(0, 8))

        on_changed()
        self.protocol("WM_DELETE_WINDOW", _cancel)
        self.grab_set()
        entry.focus_set()


class FFmpegHelpDialog(tk.Toplevel):
    """Explains FFmpeg flags, formats, and XR16 recording presets."""

    def __init__(
        self,
        parent: tk.Tk,
        on_apply_preset: Callable[[str], None],
    ) -> None:
        super().__init__(parent)
        self.title("What do these settings mean?")
        self.geometry("760x640")
        self.transient(parent)

        container = ttk.Frame(self, padding=10)
        container.pack(fill=tk.BOTH, expand=True)

        text = tk.Text(container, wrap=tk.WORD, padx=10, pady=10)
        scroll = ttk.Scrollbar(container, orient=tk.VERTICAL, command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)

        lines = [
            "WHAT THE ENCODING SETTINGS DO",
            "",
            "Channels (-ac)",
            "  Mono (1) is best for one speaker or a lectern mic: smaller files and",
            "  clearer speech. Stereo (2) keeps music, singing and room width.",
            "",
            "Sample rate (-ar)",
            "  'Source' keeps the source's own rate. 44100 Hz is the CD standard and",
            "  the safe choice for speech. 48000 Hz is best for music/video.",
            "",
            "Quality",
            "  MP3/OGG use a quality number: lower = better quality and bigger file.",
            "  Opus/M4A use a bitrate: 64 kbps is good speech, 128 kbps is music.",
            "  FLAC uses a compression level: higher = smaller file, slower encode.",
            "",
            "Audio filters (-af)",
            "  highpass=f=85       Removes low rumble, footsteps and mic thumps.",
            "  acompressor         Makes quiet and loud speech more even.",
            "  dynaudnorm          Automatically lifts quiet speakers.",
            "  loudnorm            Sets a consistent overall loudness (-16 LUFS).",
            "  afftdn              Reduces steady noise such as fans or projectors.",
            "  lowpass=f=12000     Removes hiss above the speech range.",
            "",
            "OUTPUT FORMATS",
        ]
        for fmt in OUTPUT_FORMATS:
            lines.append(f"  {fmt.label}")
            lines.append(f"    {fmt.description}")
            lines.append("")

        lines.extend(
            [
                "RECORDING TYPES — WHAT TO EXPECT",
                "",
                "  Quiet lecture / headset",
                "    Mono, 44.1 kHz, quality 4, light compression + loudness.",
                "",
                "  Noisy room / fan / projector",
                "    Mono, speech cleanup filter with afftdn.",
                "",
                "  Handheld Q&A / testimony",
                "    Mono with dynaudnorm.",
                "",
                "  Worship band / live music",
                "    Stereo, 48 kHz, quality 2, gentle highpass + loudness.",
                "",
                "  Full service (speech + music)",
                "    Stereo, 44.1 kHz, quality 3, gentle compression.",
                "",
                "Use a button below to apply a recommendation.",
            ]
        )

        text.insert("1.0", "\n".join(lines))
        text.configure(state=tk.DISABLED)

        button_row = ttk.Frame(self, padding=(10, 0, 10, 10))
        button_row.pack(fill=tk.X)
        recommendations = (
            ("Quiet lecture", "lecture"),
            ("Noisy room", "noisy_speech"),
            ("Handheld Q&A", "testimony"),
            ("Worship band", "worship"),
            ("Mixed service", "service_mix"),
        )
        for label, preset_id in recommendations:
            if preset_id in PRESET_BY_ID:
                ttk.Button(
                    button_row,
                    text=label,
                    command=lambda pid=preset_id: self._apply(pid, on_apply_preset),
                ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(button_row, text="Close", command=self.destroy).pack(side=tk.RIGHT)

    def _apply(self, preset_id: str, on_apply_preset: Callable[[str], None]) -> None:
        on_apply_preset(preset_id)
        self.destroy()


class CompletionDialog(tk.Toplevel):
    """Modal summary popup shown after conversion finishes."""

    def __init__(
        self,
        parent: tk.Tk,
        title: str,
        message: str,
        output_dir: Path | None,
        on_open_output: Callable[[], None],
        on_show_errors: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.title(title)
        self.transient(parent)
        self.resizable(False, False)

        body = ttk.Frame(self, padding=16)
        body.pack(fill=tk.BOTH, expand=True)

        ttk.Label(body, text=title, font=("TkDefaultFont", 11, "bold")).pack(
            anchor=tk.W
        )
        ttk.Label(body, text=message, wraplength=380).pack(anchor=tk.W, pady=(6, 0))

        can_open = output_dir is not None and output_dir.exists()
        if can_open:
            ttk.Label(
                body,
                text=str(output_dir),
                wraplength=380,
                foreground="#555555",
            ).pack(anchor=tk.W, pady=(6, 0))

        buttons = ttk.Frame(body)
        buttons.pack(fill=tk.X, pady=(14, 0))

        def _open() -> None:
            self.destroy()
            on_open_output()

        ttk.Button(buttons, text="Okay", command=self.destroy).pack(side=tk.RIGHT)
        if can_open:
            ttk.Button(buttons, text="Open output folder", command=_open).pack(
                side=tk.RIGHT, padx=(0, 8)
            )
        if on_show_errors is not None:
            def _errors() -> None:
                self.destroy()
                on_show_errors()

            ttk.Button(buttons, text="Show errors", command=_errors).pack(
                side=tk.RIGHT, padx=(0, 8)
            )

        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.grab_set()
        self.focus_set()


class PreflightDialog(tk.Toplevel):
    """Confirm a conversion batch, especially when originals will be deleted."""

    def __init__(
        self,
        parent: tk.Tk,
        summary: str,
        warning: str | None,
        on_start: Callable[[], None],
    ) -> None:
        super().__init__(parent)
        self.title("Ready to convert")
        self.transient(parent)
        self.resizable(False, False)
        self._on_start = on_start

        body = ttk.Frame(self, padding=16)
        body.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            body, text="Ready to convert", font=("TkDefaultFont", 12, "bold")
        ).pack(anchor=tk.W)
        ttk.Label(body, text=summary, wraplength=440).pack(
            anchor=tk.W, pady=(8, 0)
        )
        if warning:
            ttk.Label(
                body,
                text=warning,
                wraplength=440,
                style="Danger.TLabel",
            ).pack(anchor=tk.W, pady=(8, 0))

        buttons = ttk.Frame(body)
        buttons.pack(fill=tk.X, pady=(16, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side=tk.RIGHT)
        ttk.Button(
            buttons, text="Start", style="Accent.TButton", command=self._start
        ).pack(side=tk.RIGHT, padx=(0, 8))

        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.bind("<Return>", lambda _e: self._start())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.grab_set()
        self.focus_set()

    def _start(self) -> None:
        self.destroy()
        self._on_start()


class ShowErrorsDialog(tk.Toplevel):
    """List conversion failures with their full error messages."""

    def __init__(
        self,
        parent: tk.Tk,
        failures: list[dict[str, str]],
    ) -> None:
        super().__init__(parent)
        self.title("Conversion errors")
        self.transient(parent)
        self.geometry("760x460")
        self.minsize(520, 320)

        body = ttk.Frame(self, padding=12)
        body.pack(fill=tk.BOTH, expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)

        text = tk.Text(body, wrap=tk.WORD, height=16)
        scroll = ttk.Scrollbar(body, orient=tk.VERTICAL, command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        text.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")

        blocks: list[str] = []
        for failure in failures:
            name = failure.get("name") or "(unknown file)"
            error = failure.get("error") or "(no error message recorded)"
            blocks.append(f"{name}\n{error}")
        content = "\n\n" + "\n\n".join(blocks) if blocks else "No errors recorded."
        text.insert("1.0", content.strip())
        text.configure(state=tk.DISABLED)

        buttons = ttk.Frame(body)
        buttons.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(10, 0))

        def _copy() -> None:
            self.clipboard_clear()
            self.clipboard_append(content.strip())

        ttk.Button(buttons, text="Copy all", command=_copy).pack(side=tk.LEFT)
        ttk.Button(buttons, text="Close", command=self.destroy).pack(side=tk.RIGHT)

        self.protocol("WM_DELETE_WINDOW", self.destroy)


class TranscriptionDialog(tk.Toplevel):
    """Configure low-RAM local or opt-in remote transcription and optionally start."""

    def __init__(
        self,
        parent: tk.Misc,
        current: TranscriptionOptions,
        *,
        run_button_label: str = "Save Settings",
        on_confirm: Callable[[TranscriptionOptions], None],
    ) -> None:
        super().__init__(parent)
        self.title("Speech Transcription & Transcript Embedding")
        self.geometry("620x470")
        self.minsize(560, 420)
        self.transient(parent)

        self._on_confirm = on_confirm
        self.backend_var = tk.StringVar(value=current.backend)
        self.model_var = tk.StringVar(value=current.model_name)
        self.model_path_var = tk.StringVar(value=current.model_path)
        self.cli_var = tk.StringVar(value=current.whisper_cli_exe)
        self.lang_var = tk.StringVar(value=current.language)
        self.embed_var = tk.BooleanVar(value=current.embed_in_mp3)
        self.srt_var = tk.BooleanVar(value=current.export_srt)
        self.txt_var = tk.BooleanVar(value=current.export_txt)
        self.api_url_var = tk.StringVar(value=current.api_base_url)
        self.api_key_var = tk.StringVar(value=current.api_key)
        self.api_model_var = tk.StringVar(value=current.api_model)

        body = ttk.Frame(self, padding=12)
        body.pack(fill=tk.BOTH, expand=True)
        body.columnconfigure(1, weight=1)

        ttk.Label(
            body,
            text=(
                "Low-RAM Mode: Transcription runs strictly sequentially (1 file at a time).\n"
                "Recommended for ~4–6 GB RAM machines: whisper.cpp with 'tiny' (~300 MB) or 'base' (~450 MB)."
            ),
            foreground="#444444",
            wraplength=580,
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))

        ttk.Label(body, text="Backend:").grid(row=1, column=0, sticky="w", pady=3)
        backend_cb = ttk.Combobox(
            body,
            textvariable=self.backend_var,
            values=list(TRANSCRIPTION_BACKENDS),
            state="readonly",
        )
        backend_cb.grid(row=1, column=1, columnspan=2, sticky="ew", pady=3)

        ttk.Label(body, text="Model Tier:").grid(row=2, column=0, sticky="w", pady=3)
        model_cb = ttk.Combobox(
            body,
            textvariable=self.model_var,
            values=list(TRANSCRIPTION_MODELS),
            state="readonly",
        )
        model_cb.grid(row=2, column=1, sticky="ew", pady=3)
        ttk.Label(body, text="(tiny/base best for <=6 GB RAM)").grid(
            row=2, column=2, sticky="w", padx=(6, 0)
        )

        ttk.Label(body, text="Language:").grid(row=3, column=0, sticky="w", pady=3)
        ttk.Combobox(
            body,
            textvariable=self.lang_var,
            values=["auto", "en", "de", "sv", "fr", "es"],
        ).grid(row=3, column=1, sticky="ew", pady=3)

        ttk.Label(body, text="Model File (.bin):").grid(
            row=4, column=0, sticky="w", pady=3
        )
        ttk.Entry(body, textvariable=self.model_path_var).grid(
            row=4, column=1, sticky="ew", pady=3
        )
        ttk.Button(body, text="Browse…", command=self._browse_model).grid(
            row=4, column=2, padx=(6, 0), pady=3
        )

        ttk.Label(body, text="whisper-cli Path:").grid(
            row=5, column=0, sticky="w", pady=3
        )
        ttk.Entry(body, textvariable=self.cli_var).grid(
            row=5, column=1, sticky="ew", pady=3
        )
        ttk.Button(body, text="Browse…", command=self._browse_cli).grid(
            row=5, column=2, padx=(6, 0), pady=3
        )

        opts_row = ttk.Frame(body)
        opts_row.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(8, 4))
        ttk.Checkbutton(
            opts_row, text="Embed in MP3 (USLT + SYLT)", variable=self.embed_var
        ).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Checkbutton(opts_row, text="Export .srt", variable=self.srt_var).pack(
            side=tk.LEFT, padx=(0, 12)
        )
        ttk.Checkbutton(opts_row, text="Export .txt", variable=self.txt_var).pack(
            side=tk.LEFT
        )

        api_frame = ttk.LabelFrame(
            body, text="Remote API (only used if backend = openai_api)", padding=8
        )
        api_frame.grid(row=7, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        api_frame.columnconfigure(1, weight=1)

        ttk.Label(api_frame, text="API Base URL:").grid(row=0, column=0, sticky="w", pady=2)
        ttk.Entry(api_frame, textvariable=self.api_url_var).grid(
            row=0, column=1, sticky="ew", pady=2
        )
        ttk.Label(api_frame, text="API Model:").grid(row=1, column=0, sticky="w", pady=2)
        ttk.Entry(api_frame, textvariable=self.api_model_var).grid(
            row=1, column=1, sticky="ew", pady=2
        )
        ttk.Label(api_frame, text="API Key (session only):").grid(
            row=2, column=0, sticky="w", pady=2
        )
        ttk.Entry(api_frame, textvariable=self.api_key_var, show="*").grid(
            row=2, column=1, sticky="ew", pady=2
        )

        btns = ttk.Frame(body)
        btns.grid(row=8, column=0, columnspan=3, sticky="ew", pady=(14, 0))
        ttk.Button(btns, text="Cancel", command=self.destroy).pack(side=tk.RIGHT)
        ttk.Button(btns, text=run_button_label, command=self._submit).pack(
            side=tk.RIGHT, padx=(0, 8)
        )

        self.grab_set()

    def _browse_model(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self,
            title="Select whisper.cpp GGML/GGUF model",
            filetypes=[("GGML/GGUF Models", "*.bin *.gguf"), ("All Files", "*.*")],
        )
        if chosen:
            self.model_path_var.set(chosen)

    def _browse_cli(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self,
            title="Select whisper-cli executable",
        )
        if chosen:
            self.cli_var.set(chosen)

    def _submit(self) -> None:
        backend = self.backend_var.get()
        if backend == "openai_api":
            if not messagebox.askyesno(
                "Confirm Remote Upload",
                "Backend is set to 'openai_api'. Audio will be uploaded to:\n"
                f"{self.api_url_var.get().strip()}\n\nContinue?",
                parent=self,
            ):
                return
        opts = TranscriptionOptions(
            enabled=True,
            backend=backend,
            model_name=self.model_var.get(),
            model_path=self.model_path_var.get().strip(),
            whisper_cli_exe=self.cli_var.get().strip(),
            language=self.lang_var.get().strip() or "auto",
            embed_in_mp3=bool(self.embed_var.get()),
            export_srt=bool(self.srt_var.get()),
            export_txt=bool(self.txt_var.get()),
            api_base_url=self.api_url_var.get().strip()
            or "https://api.openai.com/v1",
            api_key=self.api_key_var.get(),
            api_model=self.api_model_var.get().strip() or "whisper-1",
        )
        self.destroy()
        self._on_confirm(opts)
