"""Release cycle deadline reminder notification job."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import closing
from datetime import datetime, timedelta
from typing import Any

from app.core.config import settings
from app.core.db.registries import open_main_db
from app.core.timeutil import beijing_timestamp
from app.integrations import dingtalk
from app.modules.platform import public as platform_public
from app.modules.release_lifecycle.cycles import repo as releases_repo

# Send release milestone reminders starting at 10:00 Beijing time, 5 days and 1 day ahead.
_RELEASE_REMINDER_HOUR = 10
_RELEASE_REMINDER_DAYS = (5, 1)
_RELEASE_MILESTONES = {
    "signup_deadline": "报名截止",
    "qa_deadline": "QA 截止",
    "release_date": "发布日",
}


def register_notification_jobs(poller: platform_public.NotificationPoller) -> None:
    """Register release-cycle deadline reminder jobs onto *poller*."""

    async def _release_deadlines(
        channel: dict[str, Any],
        send_once_main: Callable[[dict[str, Any], str, str], Awaitable[None]],
    ) -> None:
        now = datetime.fromisoformat(beijing_timestamp())
        if now.hour < _RELEASE_REMINDER_HOUR:
            return
        days_until = {
            (now.date() + timedelta(days=days)).isoformat(): days for days in _RELEASE_REMINDER_DAYS
        }
        with closing(open_main_db(settings.db_path)) as main:
            releases_rows = releases_repo.list_release_rows(main)
        failure: dingtalk.DingTalkError | None = None
        for release in releases_rows:
            if release["released_locked"]:
                continue
            for field, label in _RELEASE_MILESTONES.items():
                target_date = release[field].strip()[:10]
                days = days_until.get(target_date)
                if days is None:
                    continue
                key = f"release_deadlines:{release['id']}:{field}:{target_date}:{days}"
                message = (
                    f"【版本截止日期提醒】{release['name']} 版本距离 {label}"
                    f"还有 {days} 天（{target_date}）"
                )
                try:
                    await send_once_main(channel, key, message)
                except dingtalk.DingTalkError as exc:
                    failure = exc
        if failure is not None:
            raise failure

    poller.register_job("release_deadlines", _release_deadlines)
