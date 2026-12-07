"""Per-AppContext registry for background bulk app_info sync."""

from __future__ import annotations

import threading
from typing import Any

from app.core.api.errors import ApiError
from app.core.timeutil import beijing_timestamp


class AppInfoSyncJobRegistry:
    """Tracks the single active bulk app_info sync job per AppContext."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {
            "running": False,
            "release_id": "",
            "release_name": "",
            "started_at": "",
            "started_by": "",
            "finished_at": "",
            "summary": None,
        }
        self._threads: list[threading.Thread] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        with self._lock:
            threads = [t for t in self._threads if t.is_alive()]
        for thread in threads:
            thread.join(timeout=5.0)
        self.reset()

    def health(self) -> dict[str, Any]:
        state = self.get_state()
        return {"ok": True, "running": bool(state.get("running"))}

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def reset(self) -> None:
        with self._lock:
            self._state.update(
                running=False,
                release_id="",
                release_name="",
                started_at="",
                started_by="",
                finished_at="",
                summary=None,
            )
            self._threads.clear()

    def try_begin(
        self, *, release_id: str, release_name: str, user: str
    ) -> tuple[bool, dict[str, Any]]:
        with self._lock:
            if self._state["running"]:
                if self._state["release_id"] != release_id:
                    raise ApiError(409, "另一个发布周期的全量同步正在进行，请稍后重试")
                return False, dict(self._state)
            self._state.update(
                running=True,
                release_id=release_id,
                release_name=release_name,
                started_at=beijing_timestamp(),
                started_by=user,
                finished_at="",
                summary=None,
            )
            return True, dict(self._state)

    def finish(self, summary: dict[str, Any] | None) -> None:
        with self._lock:
            self._state.update(
                running=False,
                finished_at=beijing_timestamp(),
                summary=summary,
            )

    def track_thread(self, thread: threading.Thread) -> None:
        with self._lock:
            self._threads = [t for t in self._threads if t.is_alive()]
            self._threads.append(thread)
