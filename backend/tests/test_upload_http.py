"""Exercise multipart uploads through the application, not just route functions."""
import asyncio
import errno
import shutil
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from app import main
from app.config import settings
from app.main import app
from app.services import agent_files, capabilities, run_files
from app_harness import app_env_fixture  # noqa: F401


@pytest.mark.parametrize(("endpoint", "batch", "directory", "path", "expected"), [
    ("agent-files", "att-0123456789", "agent-files/att-0123456789", "", "plik.txt"),
    ("agent-files", "att-0123456789", "agent-files/att-0123456789",
     "docs/plik.txt", "docs/plik.txt"),
    ("run-files", "run-0123456789", "uploads/run-0123456789/files", "", "plik.txt"),
    ("run-files", "run-0123456789", "uploads/run-0123456789/files",
     "docs/plik.txt", "docs/plik.txt"),
])
def test_upload_through_http(app_env, endpoint, batch, directory, path, expected):

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as client:
            data = {"batch": batch, "path": path}
            if endpoint == "run-files":
                data["pick"] = "folder"
            return await client.post(f"/api/{endpoint}", data=data,
                                     files={"file": ("plik.txt", b"hello", "text/plain")})

    response = asyncio.run(scenario())
    assert response.status_code == 200, response.text
    assert (settings.data_dir / directory / expected).read_bytes() == b"hello"


@pytest.mark.parametrize(("endpoint", "batch", "directory"), [
    ("agent-files", "att-0123456789", "agent-files/att-0123456789"),
    ("run-files", "run-0123456789", "uploads/run-0123456789/files"),
])
@pytest.mark.parametrize("missing", ["batch", "nested"])
def test_upload_recovers_from_temporarily_missing_directory(
        app_env, monkeypatch, endpoint, batch, directory, missing):
    # Also exercise storage removed after application startup.
    shutil.rmtree(settings.data_dir)
    original_mkdir = Path.mkdir
    target = settings.data_dir / directory
    unavailable = target if missing == "batch" else target / "docs/api"
    failures = 0

    def flaky_mkdir(path, *args, **kwargs):
        nonlocal failures
        if path == unavailable and failures < 2:
            failures += 1
            raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(path))
        return original_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", flaky_mkdir)
    monkeypatch.setattr(capabilities, "_UPLOAD_DIR_RETRY_DELAYS", (0, 0))

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as client:
            return await client.post(f"/api/{endpoint}",
                                     data={"batch": batch, "path": "docs/api/plik.txt"},
                                     files={"file": ("plik.txt", b"hello", "text/plain")})

    response = asyncio.run(scenario())
    assert response.status_code == 200, response.text
    assert failures == 2
    assert (target / "docs/api/plik.txt").read_bytes() == b"hello"


@pytest.mark.parametrize(("endpoint", "batch", "directory"), [
    ("agent-files", "att-0123456789", "agent-files/att-0123456789"),
    ("run-files", "run-0123456789", "uploads/run-0123456789/files"),
])
@pytest.mark.parametrize("error_type", [FileNotFoundError, PermissionError])
def test_upload_directory_failure_is_bounded_and_explained(
        app_env, monkeypatch, caplog, endpoint, batch, directory, error_type):
    original_mkdir = Path.mkdir
    target = settings.data_dir / directory
    attempts = 0

    def failing_mkdir(path, *args, **kwargs):
        nonlocal attempts
        if path == target:
            attempts += 1
            code = errno.ENOENT if error_type is FileNotFoundError else errno.EACCES
            raise error_type(code, "storage probe failure", str(path))
        return original_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", failing_mkdir)
    monkeypatch.setattr(capabilities, "_UPLOAD_DIR_RETRY_DELAYS", (0, 0))

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as client:
            return await client.post(f"/api/{endpoint}", data={"batch": batch},
                                     files={"file": ("plik.txt", b"hello", "text/plain")})

    response = asyncio.run(scenario())
    assert response.status_code == 500
    if error_type is FileNotFoundError:
        assert attempts == 3
        assert "DATA_DIR" in response.json()["detail"]
        assert "network drive" in response.json()["detail"]
    else:
        assert attempts == 1
        assert "permissions" in response.json()["detail"]
    assert "storage probe failure" in caplog.text
    assert "storage probe failure" not in response.text
    assert not list(target.rglob("plik.txt"))


@pytest.mark.parametrize(("endpoint", "batch", "directory"), [
    ("agent-files", "att-0123456789", "agent-files/att-0123456789"),
    ("run-files", "run-0123456789", "uploads/run-0123456789/files"),
])
def test_upload_write_error_through_http_is_reported_and_partial_file_removed(
        app_env, monkeypatch, caplog, endpoint, batch, directory):
    original_open = Path.open
    storage_root = settings.data_dir / directory.split("/")[0]

    class FailingWriter:
        def __init__(self, path):
            self.handle = original_open(path, "wb")

        def __enter__(self):
            self.handle.__enter__()
            return self

        def __exit__(self, *args):
            return self.handle.__exit__(*args)

        def write(self, content):
            self.handle.write(content)
            raise OSError("disk full")

    def failing_open(path, mode="r", *args, **kwargs):
        if mode == "wb" and path.is_relative_to(storage_root):
            return FailingWriter(path)
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", failing_open)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as client:
            return await client.post(f"/api/{endpoint}", data={"batch": batch},
                                     files={"file": ("plik.txt", b"hello", "text/plain")})

    response = asyncio.run(scenario())
    assert response.status_code == 500
    assert "permissions" in response.json()["detail"]
    assert "disk full" not in response.json()["detail"]
    assert "disk full" in caplog.text
    assert not list((settings.data_dir / directory).rglob("plik.txt"))


@pytest.mark.parametrize(("endpoint", "service", "batch"), [
    ("agent-files", agent_files, "att-0123456789"),
    ("run-files", run_files, "run-0123456789"),
])
def test_unexpected_upload_exception_has_reference_and_server_log(
        app_env, monkeypatch, caplog, endpoint, service, batch):
    async def fail(*args):
        raise RuntimeError("unexpected upload failure")

    monkeypatch.setattr(service, "stage", fail)

    async def scenario():
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://test") as client:
            return await client.post(f"/api/{endpoint}", data={"batch": batch},
                                     files={"file": ("plik.txt", b"private contents")})

    response = asyncio.run(scenario())
    assert response.status_code == 500
    reference = response.json()["reference"]
    assert reference in caplog.text
    assert f"/api/{endpoint}" in caplog.text
    assert "unexpected upload failure" in caplog.text
    assert "unexpected upload failure" not in response.text
    assert "private contents" not in caplog.text


def test_unexpected_upload_error_before_route_is_logged(app_env, monkeypatch, caplog):
    monkeypatch.setattr(main, "settings", replace(settings, auth_token="test-token"))

    def fail(*args):
        raise RuntimeError("authentication failure")

    monkeypatch.setattr(main.hmac, "compare_digest", fail)

    async def scenario():
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://test") as client:
            return await client.post("/api/agent-files", headers={"X-App-Token": "test-token"},
                                     data={"batch": "att-0123456789"},
                                     files={"file": ("plik.txt", b"private contents")})

    response = asyncio.run(scenario())
    assert response.status_code == 500
    assert response.json()["reference"] in caplog.text
    assert "authentication failure" in caplog.text
    assert "test-token" not in caplog.text
