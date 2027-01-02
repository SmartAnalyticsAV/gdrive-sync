"""Ежедневная копия без пропусков: пора ли запускать и не идёт ли уже другая.

cron не догоняет запуск, пропущенный из-за сна или выключения компьютера. Поэтому он вызывает
`sync --daily ЧЧ:ММ` каждые 10 минут, а решение, пора ли, принимается здесь: копия нужна, если
после последнего назначенного часа ещё не было удачной.
"""

from __future__ import annotations

import fcntl
import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

# После неудачи: пауза между попытками и сколько их на один назначенный час.
RETRY_PAUSE = timedelta(minutes=30)
MAX_ATTEMPTS = 5


@dataclass
class RunLog:
    last_ok: datetime | None = None  # начало последней копии без ошибок
    last_start: datetime | None = None
    attempts: int = 0  # попыток после последнего назначенного часа

    @classmethod
    def load(cls, path: Path) -> "RunLog":
        try:
            data = json.loads(path.read_text())
            return cls(
                last_ok=_parse(data["last_ok"]),
                last_start=_parse(data["last_start"]),
                attempts=int(data["attempts"]),
            )
        except (OSError, ValueError, KeyError, TypeError):
            return cls()  # лишний запуск безвреден, пропущенный – нет

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "last_ok": self.last_ok and self.last_ok.isoformat(),
                    "last_start": self.last_start and self.last_start.isoformat(),
                    "attempts": self.attempts,
                }
            )
        )

    def start(self, now: datetime, daily: str) -> None:
        same_slot = self.last_start is not None and self.last_start >= last_slot(now, daily)
        self.attempts = self.attempts + 1 if same_slot else 1
        self.last_start = now

    def success(self) -> None:
        # Начало, а не конец: копия, начатая до назначенного часа, его не закрывает.
        self.last_ok = self.last_start


def _parse(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def last_slot(now: datetime, daily: str) -> datetime:
    """Последний наступивший назначенный час: сегодня или вчера."""
    at = datetime.strptime(daily, "%H:%M")
    slot = now.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)
    return slot if slot <= now else slot - timedelta(days=1)


def is_due(now: datetime, daily: str, log: RunLog) -> bool:
    slot = last_slot(now, daily)
    if log.last_ok is not None and log.last_ok >= slot:
        return False
    if log.last_start is None or log.last_start < slot:
        return True
    return log.attempts < MAX_ATTEMPTS and now - log.last_start >= RETRY_PAUSE


@contextmanager
def run_lock(path: Path) -> Iterator[bool]:
    """True – можно работать, False – копия уже идёт. Два запуска сразу дали бы дубли на Drive.

    Замок снимает система, даже если процесс убит.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
