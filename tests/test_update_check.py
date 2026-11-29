import json
import io
import os
import threading
import time
import urllib.error

import pytest

from pydifftools import update_check
from pydifftools import command_line


def test_check_update_reports_newer_release(monkeypatch):
    # Simulate installed version and a newer one on PyPI.
    monkeypatch.setattr(
        update_check.importlib.metadata, "version", lambda name: "1.0.0"
    )

    payload = json.dumps({"info": {"version": "2.0.0"}}).encode("utf-8")

    class DummyResponse(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    def fake_urlopen(url, timeout=1):
        return DummyResponse(payload)

    monkeypatch.setattr(update_check.urllib.request, "urlopen", fake_urlopen)

    current_version, latest_version, is_outdated = update_check.check_update(
        "pyDiffTools"
    )
    assert current_version == "1.0.0"
    assert latest_version == "2.0.0"
    assert is_outdated is True


def test_check_update_handles_offline(monkeypatch):
    # Offline or timeout errors should not raise and should not report an
    # update.
    monkeypatch.setattr(
        update_check.importlib.metadata, "version", lambda name: "1.0.0"
    )

    def offline_urlopen(url, timeout=1):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(
        update_check.urllib.request, "urlopen", offline_urlopen
    )

    current_version, latest_version, is_outdated = update_check.check_update(
        "pyDiffTools"
    )
    assert current_version == "1.0.0"
    assert latest_version is None
    assert is_outdated is False


def test_check_update_uses_newer_source_version(tmp_path, monkeypatch):
    # Editable installs can have stale dist metadata after a branch merge, so
    # prefer a newer source-tree pyproject version when available.
    monkeypatch.setattr(
        update_check.importlib.metadata, "version", lambda name: "0.1.7"
    )

    repo = tmp_path / "repo"
    package_dir = repo / "pydifftools"
    package_dir.mkdir(parents=True)
    (package_dir / "__init__.py").write_text("")
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "pyDiffTools"\nversion = "0.1.26"\n'
    )

    class DummySpec:
        origin = str(package_dir / "__init__.py")
        submodule_search_locations = [str(package_dir)]

    monkeypatch.setattr(
        update_check.importlib.util,
        "find_spec",
        lambda name: DummySpec if name == "pydifftools" else None,
    )

    payload = json.dumps({"info": {"version": "0.1.25"}}).encode("utf-8")

    class DummyResponse(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

    def fake_urlopen(url, timeout=1):
        return DummyResponse(payload)

    monkeypatch.setattr(update_check.urllib.request, "urlopen", fake_urlopen)

    current_version, latest_version, is_outdated = update_check.check_update(
        "pyDiffTools"
    )

    assert current_version == "0.1.26"
    assert latest_version == "0.1.25"
    assert is_outdated is False


def test_cli_update_check_runs_once_per_day(monkeypatch):
    # The CLI should only call out to PyPI once per UTC day and should set
    # the env var so subsequent invocations can skip the check.
    monkeypatch.delenv(
        "PYDIFFTOOLS_UPDATE_CHECK_LAST_RAN_UTC_DATE", raising=False
    )

    calls = []

    def fake_check(package_name, timeout=1):
        calls.append((package_name, timeout))
        return "1.0.0", "1.0.1", True

    monkeypatch.setattr(command_line.update_check, "check_update", fake_check)
    monkeypatch.setattr(command_line.sys, "stderr", io.StringIO())

    command_line.main([])

    today = time.strftime("%Y-%m-%d", time.gmtime())
    assert "PYDIFFTOOLS_UPDATE_CHECK_LAST_RAN_UTC_DATE" in os.environ
    assert os.environ["PYDIFFTOOLS_UPDATE_CHECK_LAST_RAN_UTC_DATE"] == today
    assert len(calls) == 1

    command_line.main([])
    assert len(calls) == 1


@pytest.mark.parametrize("command", ["cpb", "gd"])
def test_preview_dispatch_does_not_wait_for_pypi(monkeypatch, command):
    monkeypatch.delenv(
        "PYDIFFTOOLS_UPDATE_CHECK_LAST_RAN_UTC_DATE", raising=False
    )
    started = threading.Event()
    release = threading.Event()
    timed_out = threading.Event()

    def slow_check(_package):
        started.set()
        if not release.wait(5):
            timed_out.set()
        return None, None, False

    monkeypatch.setattr(command_line.update_check, "check_update", slow_check)
    try:
        try:
            command_line.main([command, "--help"])
        except SystemExit as exc:
            assert exc.code == 0
        assert started.wait(2)
        assert not timed_out.is_set()
    finally:
        release.set()
