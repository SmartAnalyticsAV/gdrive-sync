"""Тесты DriveClient без сети: докачка крупных файлов после обрыва."""

from __future__ import annotations

import httplib2
import pytest
from googleapiclient.errors import HttpError

from gdrive_sync import drive
from gdrive_sync.drive import RESUMABLE_THRESHOLD, DriveClient


class FakeRequest:
    """Запрос на заливку: next_chunk отдаёт шаги по сценарию."""

    def __init__(self, steps):
        self._steps = list(steps)
        self.calls = 0

    def next_chunk(self):
        self.calls += 1
        step = self._steps.pop(0)
        if isinstance(step, BaseException):
            raise step
        return None, step  # None = часть принята, dict = файл залит целиком


class Answer:
    """Запрос с готовым ответом или ошибкой."""

    def __init__(self, value):
        self.value = value

    def execute(self, **kwargs):
        if isinstance(self.value, BaseException):
            raise self.value
        return self.value


class FakeService:
    def __init__(self, request, stored=None):
        self.request = request
        self.stored = stored  # что уже лежит на Drive под этим id
        self.created = 0
        self.bodies = []

    def files(self):
        return self

    def generateIds(self, count, space):
        return Answer({"ids": [f"gen{n}" for n in range(count)]})

    def list(self, **kwargs):
        return Answer({"files": []})

    def get(self, fileId, fields):
        return Answer({"id": fileId, **self.stored})

    def create(self, body, **kwargs):
        self.created += 1
        self.bodies.append(body)
        return self.request

    def update(self, **kwargs):
        self.created += 1
        return self.request


DONE = {"id": "f1", "name": "video.mts", "md5Checksum": "m"}


def http_error(status):
    return HttpError(httplib2.Response({"status": status}), b"")


@pytest.fixture
def big_file(tmp_path):
    path = tmp_path / "video.mts"
    with path.open("wb") as fh:
        fh.truncate(RESUMABLE_THRESHOLD)
    return path


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    waits = []
    monkeypatch.setattr(drive.time, "sleep", waits.append)
    return waits


@pytest.mark.parametrize(
    "failure",
    [ConnectionResetError("reset"), TimeoutError("timeout"),
     httplib2.ServerNotFoundError("dns"), http_error(503)],
)
def test_upload_resumes_after_failure_in_same_request(big_file, failure):
    request = FakeRequest([None, failure, None, DONE])
    service = FakeService(request)

    result = DriveClient(service).upload_file(big_file, "video.mts", "p", 0.0)

    assert result.id == "f1"
    assert request.calls == 4
    assert service.created == 1  # докачка, а не новый файл на Drive


def test_update_resumes_after_failure(big_file):
    service = FakeService(FakeRequest([ConnectionResetError("reset"), DONE]))

    assert DriveClient(service).update_file("f1", big_file, 0.0).id == "f1"
    assert service.created == 1


def test_upload_gives_up_after_repeated_failures(big_file, no_sleep):
    request = FakeRequest([ConnectionResetError("reset")] * 50)

    with pytest.raises(ConnectionResetError):
        DriveClient(FakeService(request)).upload_file(big_file, "v", "p", 0.0)

    assert request.calls == drive._MAX_CHUNK_FAILURES
    assert max(no_sleep) <= 60


def test_successful_chunk_resets_failure_counter(big_file):
    steps = [ConnectionResetError("reset"), None] * (drive._MAX_CHUNK_FAILURES + 3) + [DONE]

    result = DriveClient(FakeService(FakeRequest(steps))).upload_file(big_file, "v", "p", 0.0)

    assert result.id == "f1"


def test_upload_does_not_retry_permanent_error(big_file):
    request = FakeRequest([http_error(404), DONE])

    with pytest.raises(HttpError):
        DriveClient(FakeService(request)).upload_file(big_file, "v", "p", 0.0)

    assert request.calls == 1


def test_every_new_file_gets_its_own_id_in_advance(tmp_path):
    (tmp_path / "a").write_bytes(b"1")
    service = FakeService(Answer(DONE))
    client = DriveClient(service)

    client.upload_file(tmp_path / "a", "a", "p", 0.0)
    client.upload_file(tmp_path / "a", "a", "p", 0.0)

    ids = [b["id"] for b in service.bodies]
    assert len(set(ids)) == 2 and all(i.startswith("gen") for i in ids)


def test_repeated_create_of_stored_file_is_success(tmp_path):
    """httplib2 сам повторил запрос: первый Drive принял, на второй ответил 409."""
    (tmp_path / "a").write_bytes(b"1")
    md5 = "c4ca4238a0b923820dcc509a6f75849b"
    service = FakeService(Answer(http_error(409)), stored={"name": "a", "md5Checksum": md5})

    result = DriveClient(service).upload_file(tmp_path / "a", "a", "p", 0.0)

    assert (result.id, result.md5, service.created) == (service.bodies[0]["id"], md5, 1)


def test_file_changed_between_attempts_is_updated_in_place(tmp_path):
    (tmp_path / "a").write_bytes(b"new")
    service = FakeService(Answer(http_error(409)), stored={"name": "a", "md5Checksum": "old"})
    updated = []
    service.update = lambda fileId, **kw: updated.append(fileId) or Answer({"id": fileId})

    DriveClient(service).upload_file(tmp_path / "a", "a", "p", 0.0)

    assert updated == [service.bodies[0]["id"]]


def test_repeated_create_of_folder_is_success():
    service = FakeService(Answer(http_error(409)))

    folder_id, created = DriveClient(service).ensure_folder("Фото", "p")

    assert created and folder_id == service.bodies[0]["id"]
