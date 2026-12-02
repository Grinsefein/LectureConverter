"""Audio Content Checker dialog: measure loudness consistency before publishing."""

from __future__ import annotations

from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from chapelsound.fs_utils import find_source_files
from chapelsound.loudness import (
    DEFAULT_MAX_TRUE_PEAK_DBTP,
    DEFAULT_TARGET_LUFS,
    DEFAULT_TOLERANCE_LU,
    LoudnessBatch,
    analyze_batch,
    format_report_line,
)
from chapelsound.gui.tooltip import add_tooltip

AUDIO_FILE_TYPES = [
    ("Audio files", "*.wav *.WAV *.flac *.FLAC *.mp3 *.MP3 *.m4a *.M4A *.ogg *.OGG *.opus *.OPUS"),
    ("All files", "*.*"),
]


class LoudnessDialog(tk.Toplevel):
    """Measure integrated loudness / true peak for a batch of recordings."""

    def __init__(
        self,
        parent: tk.Misc,
        paths: list[Path],
        ffmpeg_exe: str = "ffmpeg",
        *,
        target_lufs: float = DEFAULT_TARGET_LUFS,
        tolerance_lu: float = DEFAULT_TOLERANCE_LU,
        logger=None,
    ) -> None:
        super().__init__(parent)
        self.title("Audio Content Checker")
        self.geometry("980x620")
        self.minsize(720, 440)
        self.transient(parent)

        self._paths = self._unique_existing(paths)
        self._ffmpeg_exe = ffmpeg_exe
        self._logger = logger
        self._queue: queue.Queue[tuple] = queue.Queue()
        self._cancel_event = threading.Event()
        self._worker: threading.Thread | None = None
        self._poll_id: str | None = None
        self._batch: LoudnessBatch | None = None

        self.target_var = tk.StringVar(value=f"{target_lufs:g}")
        self.tolerance_var = tk.StringVar(value=f"{tolerance_lu:g}")
        self.peak_var = tk.StringVar(value=f"{DEFAULT_MAX_TRUE_PEAK_DBTP:g}")
        self.summary_var = tk.StringVar(value="No audio analysed yet.")
        self.progress_var = tk.StringVar(value="Ready")
        self._file_count_var = tk.StringVar(value="")

        self._build_ui()
        self._refresh_file_list()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<Escape>", lambda _event: self._on_close())
        self.lift()
        self.focus_set()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        outer = ttk.Frame(self, padding=12)
        outer.pack(fill=tk.BOTH, expand=True)

        ttk.Label(
            outer,
            text="Audio Content Checker",
            font=("TkDefaultFont", 13, "bold"),
        ).pack(anchor=tk.W)
        ttk.Label(
            outer,
            text=(
                "Measures integrated loudness (LUFS), true peak, and dynamic range "
                "with ffmpeg loudnorm. Files are only read, never changed."
            ),
            foreground="#555555",
            wraplength=920,
        ).pack(anchor=tk.W, pady=(2, 8))

        settings = ttk.Frame(outer)
        settings.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(settings, text="Target:").pack(side=tk.LEFT)
        target_spin = ttk.Spinbox(
            settings, from_=-40, to=-5, increment=0.5, width=6, textvariable=self.target_var
        )
        target_spin.pack(side=tk.LEFT, padx=(4, 2))
        ttk.Label(settings, text="LUFS").pack(side=tk.LEFT)
        add_tooltip(target_spin, "Loudness the batch should sit near (speech is usually -16 LUFS)")

        ttk.Label(settings, text="   Tolerance:").pack(side=tk.LEFT)
        tol_spin = ttk.Spinbox(
            settings, from_=0.5, to=12, increment=0.5, width=5, textvariable=self.tolerance_var
        )
        tol_spin.pack(side=tk.LEFT, padx=(4, 2))
        ttk.Label(settings, text="LU").pack(side=tk.LEFT)
        add_tooltip(tol_spin, "How far a file may drift from the target before it is flagged")

        ttk.Label(settings, text="   Max true peak:").pack(side=tk.LEFT)
        peak_spin = ttk.Spinbox(
            settings, from_=-6, to=0, increment=0.5, width=5, textvariable=self.peak_var
        )
        peak_spin.pack(side=tk.LEFT, padx=(4, 2))
        ttk.Label(settings, text="dBTP").pack(side=tk.LEFT)
        add_tooltip(peak_spin, "Peaks above this value are likely to clip after lossy encoding")

        actions = ttk.Frame(outer)
        actions.pack(fill=tk.X, pady=(0, 8))
        self.analyze_btn = ttk.Button(
            actions, text="Analyze", command=self._start_analysis
        )
        self.analyze_btn.pack(side=tk.LEFT)
        self.cancel_btn = ttk.Button(
            actions, text="Cancel", command=self._cancel_analysis, state=tk.DISABLED
        )
        self.cancel_btn.pack(side=tk.LEFT, padx=(6, 0))
        add_tooltip(
            self.analyze_btn,
            "Analyze every listed file (can take a while for long recordings)",
        )
        ttk.Button(actions, text="Add Files…", command=self._add_files).pack(
            side=tk.LEFT, padx=(18, 0)
        )
        ttk.Button(actions, text="Add Folder…", command=self._add_folder).pack(
            side=tk.LEFT, padx=(6, 0)
        )
        ttk.Button(actions, text="Remove Selected", command=self._remove_selected).pack(
            side=tk.LEFT, padx=(6, 0)
        )
        ttk.Button(actions, text="Copy Report", command=self._copy_report).pack(
            side=tk.RIGHT
        )

        table_frame = ttk.Frame(outer)
        table_frame.pack(fill=tk.BOTH, expand=True)
        columns = ("file", "lufs", "peak", "lra", "status")
        self.tree = ttk.Treeview(
            table_frame, columns=columns, show="headings", selectmode="extended"
        )
        headings = {
            "file": ("File", 330),
            "lufs": ("Integrated LUFS", 120),
            "peak": ("True Peak dBTP", 120),
            "lra": ("LRA (LU)", 90),
            "status": ("Status / Issue", 290),
        }
        for col, (text, width) in headings.items():
            self.tree.heading(col, text=text)
            self.tree.column(
                col,
                width=width,
                anchor=tk.W if col in ("file", "status") else tk.CENTER,
            )
        yscroll = ttk.Scrollbar(table_frame, orient=tk.VERTICAL, command=self.tree.yview)
        xscroll = ttk.Scrollbar(table_frame, orient=tk.HORIZONTAL, command=self.tree.xview)
        self.tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)
        self.tree.tag_configure("ok", foreground="#1b6b2e")
        self.tree.tag_configure("warn", foreground="#a05000")
        self.tree.tag_configure("error", foreground="#a00000")

        footer = ttk.Frame(outer)
        footer.pack(fill=tk.X, pady=(8, 0))
        ttk.Label(footer, textvariable=self._file_count_var).pack(side=tk.LEFT)
        ttk.Label(footer, textvariable=self.progress_var).pack(side=tk.LEFT, padx=(16, 0))
        self.progress = ttk.Progressbar(footer, mode="determinate", length=180)
        self.progress.pack(side=tk.RIGHT)

        ttk.Label(
            outer, textvariable=self.summary_var, justify=tk.LEFT, wraplength=940
        ).pack(anchor=tk.W, pady=(8, 0))

        ttk.Button(outer, text="Close", command=self._on_close).pack(
            anchor=tk.E, pady=(8, 0)
        )

    # ----------------------------------------------------------- file list
    @staticmethod
    def _unique_existing(paths: list[Path]) -> list[Path]:
        seen: set[str] = set()
        result: list[Path] = []
        for path in paths:
            try:
                key = str(path.resolve())
            except OSError:
                key = str(path)
            if key in seen:
                continue
            seen.add(key)
            result.append(path)
        return sorted(result, key=lambda p: p.name.lower())

    def _refresh_file_list(self) -> None:
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        self._batch = None
        for path in self._paths:
            self.tree.insert(
                "",
                tk.END,
                iid=str(path),
                values=(path.name, "", "", "", "Not analysed"),
            )
        missing = sum(1 for p in self._paths if not p.is_file())
        suffix = f" ({missing} missing)" if missing else ""
        self._file_count_var.set(f"{len(self._paths)} file(s){suffix}")

    def _add_files(self) -> None:
        chosen = filedialog.askopenfilenames(
            parent=self, title="Add audio files", filetypes=AUDIO_FILE_TYPES
        )
        if chosen:
            self._paths = self._unique_existing(
                self._paths + [Path(p) for p in chosen]
            )
            self._refresh_file_list()

    def _add_folder(self) -> None:
        chosen = filedialog.askdirectory(parent=self, title="Add all recordings in a folder")
        if not chosen:
            return
        folder = Path(chosen)
        try:
            found = find_source_files(folder, self._logger)
        except OSError as exc:
            messagebox.showerror("Could Not Read Folder", str(exc), parent=self)
            return
        if not found:
            messagebox.showinfo(
                "No Recordings Found",
                "No .wav or .flac recordings were found in that folder.",
                parent=self,
            )
            return
        self._paths = self._unique_existing(self._paths + found)
        self._refresh_file_list()

    def _remove_selected(self) -> None:
        selected = {Path(str(iid)) for iid in self.tree.selection()}
        if not selected:
            return
        self._paths = [p for p in self._paths if p not in selected]
        self._refresh_file_list()

    # ------------------------------------------------------------ analysis
    def _settings(self) -> tuple[float, float, float] | None:
        try:
            target = float(self.target_var.get())
            tolerance = float(self.tolerance_var.get())
            peak = float(self.peak_var.get())
        except ValueError:
            messagebox.showerror(
                "Invalid Setting",
                "Target, tolerance, and peak must be numbers.",
                parent=self,
            )
            return None
        if not -40 <= target <= -5 or not 0 < tolerance <= 20 or not -20 <= peak <= 0:
            messagebox.showerror(
                "Invalid Setting",
                "Use a target between -40 and -5 LUFS, tolerance 0–20 LU, "
                "and peak between -20 and 0 dBTP.",
                parent=self,
            )
            return None
        return target, tolerance, peak

    def _start_analysis(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        paths = [p for p in self._paths if p.is_file()]
        if not paths:
            messagebox.showinfo(
                "Nothing to Analyse",
                "Add at least one existing audio file first.",
                parent=self,
            )
            return
        settings = self._settings()
        if settings is None:
            return
        target, tolerance, peak = settings
        self._cancel_event.clear()
        self._batch = None
        self.progress.configure(value=0, maximum=max(len(paths), 1))
        self.summary_var.set("Analysing…")
        self._set_busy(True)
        self._worker = threading.Thread(
            target=self._run_analysis,
            args=(paths, target, tolerance, peak),
            daemon=True,
        )
        self._worker.start()
        self._poll()

    def _run_analysis(
        self, paths: list[Path], target: float, tolerance: float, peak: float
    ) -> None:
        try:
            batch = analyze_batch(
                paths,
                self._ffmpeg_exe,
                target_lufs=target,
                tolerance_lu=tolerance,
                max_true_peak=peak,
                cancel_event=self._cancel_event,
                progress_callback=lambda done, total, name: self._queue.put(
                    ("progress", done, total, name)
                ),
                logger=self._logger,
            )
            self._queue.put(("done", batch))
        except Exception as exc:  # pragma: no cover - defensive GUI guard
            self._queue.put(("error", str(exc)))

    def _poll(self) -> None:
        self._poll_id = None
        done: LoudnessBatch | None = None
        error: str | None = None
        while True:
            try:
                msg = self._queue.get_nowait()
            except queue.Empty:
                break
            if msg[0] == "progress":
                done_count, total, name = msg[1], msg[2], msg[3]
                self.progress.configure(maximum=max(total, 1), value=done_count)
                self.progress_var.set(f"{done_count}/{total}  {name}")
            elif msg[0] == "done":
                done = msg[1]
            elif msg[0] == "error":
                error = msg[1]
        if done is not None:
            self._render_batch(done)
            self._set_busy(False)
        elif error is not None:
            self.progress_var.set("Failed")
            self.summary_var.set(f"Analysis failed: {error}")
            self._set_busy(False)
        else:
            self._poll_id = self.after(120, self._poll)

    def _render_batch(self, batch: LoudnessBatch) -> None:
        self._batch = batch
        for report in batch.reports:
            iid = str(report.path)
            if not self.tree.exists(iid):
                self.tree.insert("", tk.END, iid=iid, values=(report.path.name,))
            if report.error:
                tag, status = "error", report.error
            elif report.ok:
                tag, status = "ok", "OK — matches target range"
            else:
                tag, status = "warn", "; ".join(report.issues)
            self.tree.item(
                iid,
                values=(
                    report.path.name,
                    "-" if report.integrated_lufs is None else f"{report.integrated_lufs:.1f}",
                    "-" if report.true_peak_dbtp is None else f"{report.true_peak_dbtp:.1f}",
                    "-" if report.lra_lu is None else f"{report.lra_lu:.1f}",
                    status,
                ),
                tags=(tag,),
            )

        measured = len(batch.measured)
        outliers = len(batch.outliers)
        spread = batch.spread_lu
        verdict = "consistent" if batch.consistent else "NOT consistent"
        lines = [
            f"Target {batch.target_lufs:g} LUFS ± {batch.tolerance_lu:g} LU — "
            f"{measured} measured, {outliers} flagged.",
            f"Batch is {verdict}."
            + (f" Loudness spread: {spread:.1f} LU." if spread is not None else ""),
        ]
        if outliers:
            lines.append(
                "Tip: choose a preset that uses loudnorm (e.g. Speech Cleanup) "
                "or run the quiet files through the converter before publishing."
            )
        self.summary_var.set("\n".join(lines))
        self.progress_var.set("Done")

    def _cancel_analysis(self) -> None:
        self._cancel_event.set()
        self.progress_var.set("Cancelling…")

    def _set_busy(self, busy: bool) -> None:
        state = tk.DISABLED if busy else tk.NORMAL
        self.analyze_btn.configure(state=state)
        self.cancel_btn.configure(state=tk.NORMAL if busy else tk.DISABLED)

    # ------------------------------------------------------------- report
    def _copy_report(self) -> None:
        if self._batch is None:
            messagebox.showinfo("No Report", "Analyze the files first.", parent=self)
            return
        batch = self._batch
        lines = [
            f"Audio Content Check — target {batch.target_lufs:g} LUFS ±{batch.tolerance_lu:g} LU",
            "",
        ]
        for report in batch.reports:
            lines.append(format_report_line(report))
        if batch.spread_lu is not None:
            lines.append("")
            lines.append(f"Loudness spread: {batch.spread_lu:.1f} LU")
        self.clipboard_clear()
        self.clipboard_append("\n".join(lines))
        self.progress_var.set("Report copied to clipboard")

    def _on_close(self) -> None:
        self._cancel_event.set()
        if self._poll_id is not None:
            try:
                self.after_cancel(self._poll_id)
            except tk.TclError:
                pass
            self._poll_id = None
        self.destroy()
