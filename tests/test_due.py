"""Когда пора запускать ежедневную копию и не идёт ли уже другая."""

from datetime import datetime

import pytest

from gdrive_sync.due import RunLog, is_due, run_lock


def at(text):
    return datetime.fromisoformat(f"2027-01-{text}")


def log(ok=None, started=None, attempts=0):
    return RunLog(last_ok=ok and at(ok), last_start=started and at(started), attempts=attempts)


@pytest.mark.parametrize(
    "now, state, expected",
    [
        ("02T12:00", log(ok="01T12:09", started="01T12:00", attempts=1), True),
        ("02T11:50", log(ok="01T12:09", started="01T12:00", attempts=1), False),
        ("02T12:20", log(ok="02T12:09", started="02T12:00", attempts=1), False),
        # спал или был выключен в полдень – запуск после пробуждения или включения
        ("02T15:10", log(ok="01T12:09", started="01T12:00", attempts=1), True),
        # пропущен вчерашний полдень, включили утром – не ждать сегодняшнего
        ("03T08:00", log(ok="01T12:09", started="01T12:00", attempts=1), True),
        # копия начата до полудня (догоняла вчерашнюю) – сегодняшняя всё равно нужна
        ("02T12:10", log(ok="02T11:50", started="02T11:50", attempts=1), True),
        # ни одного запуска ещё не было
        ("02T09:00", log(), True),
        # прошлая попытка сорвалась: следующая через полчаса, а не через 10 минут
        ("02T12:20", log(ok="01T12:09", started="02T12:00", attempts=1), False),
        ("02T12:30", log(ok="01T12:09", started="02T12:00", attempts=1), True),
        # пять неудач за день – ждём завтрашнего полудня
        ("02T20:00", log(ok="01T12:09", started="02T17:00", attempts=5), False),
        ("03T12:00", log(ok="01T12:09", started="02T17:00", attempts=5), True),
    ],
)
def test_is_due(now, state, expected):
    assert is_due(at(now), "12:00", state) is expected


def test_attempts_are_counted_per_day_and_survive_restart(tmp_path):
    path = tmp_path / "last_run.json"
    state = RunLog.load(path)
    state.start(at("02T12:00"), "12:00")
    state.start(at("02T13:00"), "12:00")
    state.save(path)
    state = RunLog.load(path)
    assert (state.attempts, state.last_start) == (2, at("02T13:00"))
    state.start(at("03T12:00"), "12:00")
    assert state.attempts == 1


def test_broken_state_file_means_run(tmp_path):
    path = tmp_path / "last_run.json"
    path.write_text("{оборвано")
    assert is_due(at("02T09:00"), "12:00", RunLog.load(path))


def test_lock_lets_only_one_run(tmp_path):
    with run_lock(tmp_path / "run.lock") as first:
        with run_lock(tmp_path / "run.lock") as second:
            assert (first, second) == (True, False)
    with run_lock(tmp_path / "run.lock") as again:
        assert again
