"""Shared GUI job coordination so background operations never collide."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

EXCLUSIVE_JOB_KINDS = frozenset(
    {"namer_pipeline", "manual_conversion", "scan", "checksum"}
)
VALID_JOB_KINDS = EXCLUSIVE_JOB_KINDS | frozenset({"loudness"})


@dataclass(frozen=True)
class JobSnapshot:
    """Observable state of the active background job."""

    token: int | None
    kind: str | None
    label: str
    fraction: float | None
    total: int
    busy: bool
    summary: str = ""


class JobCoordinator:
    """Coordinates exclusive GUI jobs and broadcasts status updates."""

    def __init__(self) -> None:
        self._next_token = 1
        self._active_token: int | None = None
        self._active_kind: str | None = None
        self._active_label: str = "Ready"
        self._active_fraction: float | None = 0.0
        self._active_total: int = 0
        self._cancel_cb: Callable[[], None] | None = None
        self._subscribers: list[Callable[[JobSnapshot], None]] = []

    def subscribe(self, callback: Callable[[JobSnapshot], None]) -> None:
        if callback not in self._subscribers:
            self._subscribers.append(callback)

    def unsubscribe(self, callback: Callable[[JobSnapshot], None]) -> None:
        if callback in self._subscribers:
            self._subscribers.remove(callback)

    def is_busy(self) -> bool:
        return self._active_token is not None

    @property
    def active_kind(self) -> str | None:
        return self._active_kind

    @property
    def active_label(self) -> str:
        return self._active_label

    def can_begin(self, kind: str) -> bool:
        if kind not in VALID_JOB_KINDS:
            raise ValueError(f"Unknown job kind: {kind!r}")
        if self._active_token is None:
            return True
        if kind in EXCLUSIVE_JOB_KINDS:
            return False
        return self._active_kind not in EXCLUSIVE_JOB_KINDS

    def begin_job(
        self,
        kind: str,
        label: str,
        total: int = 0,
        *,
        on_cancel: Callable[[], None] | None = None,
    ) -> int | None:
        """Start a job and return its token, or ``None`` if another job owns the lock."""
        if not self.can_begin(kind):
            return None
        token = self._next_token
        self._next_token += 1
        self._active_token = token
        self._active_kind = kind
        self._active_label = label
        self._active_total = max(0, int(total))
        self._active_fraction = None if self._active_total == 0 else 0.0
        self._cancel_cb = on_cancel
        self._notify()
        return token

    def update_job(
        self,
        token: int | None,
        fraction: float | None = None,
        text: str | None = None,
    ) -> None:
        if token is None or token != self._active_token:
            return
        if fraction is not None:
            self._active_fraction = max(0.0, min(1.0, float(fraction)))
        if text is not None:
            self._active_label = text
        self._notify()

    def finish_job(
        self, token: int | None, summary: str = "Ready"
    ) -> None:
        if token is None or token != self._active_token:
            return
        self._active_token = None
        self._active_kind = None
        self._active_label = summary or "Ready"
        self._active_fraction = 0.0
        self._active_total = 0
        self._cancel_cb = None
        self._notify(summary=summary or "Ready")

    def cancel_active_job(self) -> bool:
        if self._active_token is None or self._cancel_cb is None:
            return False
        self._cancel_cb()
        return True

    def snapshot(self, summary: str = "") -> JobSnapshot:
        return JobSnapshot(
            token=self._active_token,
            kind=self._active_kind,
            label=self._active_label,
            fraction=self._active_fraction,
            total=self._active_total,
            busy=self._active_token is not None,
            summary=summary,
        )

    def _notify(self, summary: str = "") -> None:
        snap = self.snapshot(summary=summary)
        for callback in list(self._subscribers):
            callback(snap)
