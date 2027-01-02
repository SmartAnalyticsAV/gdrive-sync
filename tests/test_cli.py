"""Команда sync --daily: запускается, когда пора, и помнит итог."""

import json

import pytest
from typer.testing import CliRunner

from gdrive_sync import cli
from gdrive_sync.due import run_lock
from gdrive_sync.sync import SyncStats


@pytest.fixture
def job(tmp_path, monkeypatch):
    monkeypatch.setenv("GDRIVE_SYNC_HOME", str(tmp_path / "state"))
    (tmp_path / "config.toml").write_text(
        f'[drive]\ndest_folder = "B"\n[[sources]]\npath = "{tmp_path}"\n'
    )
    monkeypatch.setattr(cli.auth, "get_credentials", lambda interactive: None)
    monkeypatch.setattr(cli.auth, "build_service", lambda creds: None)

    class Job:
        state = tmp_path / "state"
        stats = SyncStats(uploaded=1)
        runs = 0

        def sync(self, *args):
            result = CliRunner().invoke(
                cli.app, ["sync", "-c", str(tmp_path / "config.toml"), *args]
            )
            assert result.exception is None or isinstance(result.exception, SystemExit)
            return result

        def saved(self):
            return json.loads((self.state / "last_run.json").read_text())

    job = Job()

    def fake_run(*args, **kwargs):
        job.runs += 1
        return job.stats

    monkeypatch.setattr(cli, "run_sync", fake_run)
    return job


def test_daily_runs_once_then_stays_silent(job):
    assert "загружено: 1" in job.sync("--daily", "12:00").output
    second = job.sync("--daily", "12:00")
    assert (job.runs, second.output, second.exit_code) == (1, "", 0)


def test_daily_run_with_errors_is_not_counted_as_done(job):
    job.stats = SyncStats(errors=2)
    job.sync("--daily", "12:00")
    assert job.saved()["last_ok"] is None
    assert job.saved()["attempts"] == 1


def test_failed_login_is_not_counted_as_done(job, monkeypatch):
    def no_login(interactive):
        raise cli.auth.AuthError("нет входа")

    monkeypatch.setattr(cli.auth, "get_credentials", no_login)
    assert job.sync("--daily", "12:00").exit_code == 1
    assert job.saved()["last_ok"] is None


def test_manual_run_does_not_replace_daily(job):
    """Вручную могли запустить другой конфиг."""
    job.sync()
    job.sync("--daily", "12:00")
    assert job.runs == 2


def test_second_run_at_the_same_time_is_refused(job):
    job.state.mkdir()
    with run_lock(job.state / "run.lock"):
        manual = job.sync()
        daily = job.sync("--daily", "12:00")
    assert job.runs == 0
    assert manual.exit_code == 1 and "уже идёт" in manual.output
    assert (daily.exit_code, daily.output) == (0, "")


def test_wrong_time_is_explained(job):
    result = job.sync("--daily", "25:00")
    assert result.exit_code != 0 and job.runs == 0
