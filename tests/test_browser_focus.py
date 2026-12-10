import json
import os

import pytest

from pydifftools import browser_lifecycle

TITLE = 'A "quoted" preview'
SEARCH = json.dumps({"source": "/tmp/notes.md", "line": 3})


class FakeBrowser:
    def __init__(self, found=True):
        self.found = found

    def execute_script(self, script, *args):
        if "document.title" in script:
            return TITLE
        return self.found


@pytest.fixture
def desktop(monkeypatch):
    # Start every test from a Linux session with no display variables, and
    # record wmctrl calls instead of running them.
    monkeypatch.setattr(browser_lifecycle.sys, "platform", "linux")
    for name in [
        "XDG_SESSION_TYPE",
        "WAYLAND_DISPLAY",
        "XDG_CURRENT_DESKTOP",
        "DISPLAY",
    ]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        browser_lifecycle.shutil, "which", lambda name: "/usr/bin/" + name
    )
    commands = []
    monkeypatch.setattr(
        browser_lifecycle.subprocess,
        "run",
        lambda command, check: commands.append(command),
    )
    return commands


def test_x11_focuses_with_wmctrl(desktop, monkeypatch):
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    monkeypatch.setenv("DISPLAY", ":0")
    assert browser_lifecycle.forward_search_in_browser(FakeBrowser(), SEARCH)
    assert desktop == [["wmctrl", "-a", TITLE]]


def test_unmapped_line_does_not_focus(desktop, monkeypatch):
    monkeypatch.setenv("DISPLAY", ":0")
    assert not browser_lifecycle.forward_search_in_browser(
        FakeBrowser(found=False), SEARCH
    )
    assert desktop == []


def test_kde_wayland_runs_kwin_script(desktop, monkeypatch):
    QtDBus = pytest.importorskip("PySide6.QtDBus")
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setenv("DISPLAY", ":1")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    calls = []

    class FakeBus:
        def isConnected(self):
            return True

    class FakeReply:
        def __init__(self, arguments):
            self._arguments = arguments

        def errorMessage(self):
            return ""

        def arguments(self):
            return self._arguments

    class FakeInterface:
        def __init__(self, service, path, interface, bus):
            self.path = path

        def call(self, method, *args):
            if method == "loadScript":
                with open(args[0]) as script_file:
                    calls.append((method, script_file.read(), args[1]))
                return FakeReply([7])
            calls.append((self.path, method))
            return FakeReply([True])

    monkeypatch.setattr(
        QtDBus.QDBusConnection, "sessionBus", staticmethod(FakeBus)
    )
    monkeypatch.setattr(QtDBus, "QDBusInterface", FakeInterface)
    assert browser_lifecycle.forward_search_in_browser(FakeBrowser(), SEARCH)
    script_name = f"pydifft_focus_{os.getpid()}"
    assert calls[0] == ("/Scripting", "unloadScript")
    assert calls[1][0] == "loadScript"
    assert json.dumps(TITLE) in calls[1][1]
    assert "workspace.activeWindow = w" in calls[1][1]
    assert calls[1][2] == script_name
    assert calls[2:] == [
        ("/Scripting/Script7", "run"),
        ("/Scripting", "unloadScript"),
    ]
    assert desktop == []


def test_other_wayland_reports_unsupported(desktop, monkeypatch, capsys):
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.setenv("DISPLAY", ":1")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
    assert browser_lifecycle.forward_search_in_browser(FakeBrowser(), SEARCH)
    assert desktop == []
    assert "XDG_CURRENT_DESKTOP=GNOME" in capsys.readouterr().out
