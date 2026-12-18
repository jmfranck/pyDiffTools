import os
import subprocess
from unittest.mock import Mock

import pytest

from pydifftools.git_gd import main, numstat_for_paths


def test_history_merge_lanes_refs_and_old_commits(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from pydifftools.git_gd_history import HistoryWindow

    monkeypatch.chdir(tmp_path)

    def git(*args, seconds=0):
        date = f"{946728000 + seconds} +0000"
        return subprocess.check_output(
            ["git", *args], text=True,
            env=dict(os.environ, GIT_AUTHOR_DATE=date,
                     GIT_COMMITTER_DATE=date),
        ).strip()

    git("init", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.com")
    git("commit", "--allow-empty", "-m", "old")
    old = git("rev-parse", "HEAD")
    git("commit", "--allow-empty", "-m", "fork", seconds=1)
    fork = git("rev-parse", "HEAD")
    git("checkout", "-b", "topic")
    git("commit", "--allow-empty", "-m", "topic work", seconds=4)
    topic = git("rev-parse", "HEAD")
    git("tag", "-a", "release", "-m", "release")
    git("checkout", "main")
    git("commit", "--allow-empty", "-m", "main work", seconds=2)
    main = git("rev-parse", "HEAD")
    git("merge", "--no-ff", "topic", "-m", "merge topic", seconds=3)
    merge = git("rev-parse", "HEAD")
    app = QApplication.instance() or QApplication([])
    window = HistoryWindow("repo")
    commits = window.commits
    by_oid = {commit.oid: commit for commit in commits}
    assert old in by_oid
    assert by_oid[old].date == "2000-01-01T12:00:00+00:00"
    assert by_oid[old].author == "Test"
    assert by_oid[merge].parents == [main, topic]
    assert by_oid[merge].lane == by_oid[main].lane == by_oid[fork].lane
    assert by_oid[topic].lane != by_oid[merge].lane
    assert by_oid[topic].label == "release"
    assert by_oid[merge].label == "main"
    assert [commit.oid for commit in commits] == [
        topic, merge, main, fork, old,
    ]
    window.close()
    assert app is not None


@pytest.mark.parametrize("head_index", [73, 76])
def test_history_pagination_across_branches(tmp_path, monkeypatch, head_index):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.chdir(tmp_path)
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from pydifftools.git_gd_history import CommitBubble, HistoryWindow

    def git(*args, seconds=0):
        date = f"{978307200 + seconds} +0000"
        return subprocess.check_output(
            ["git", *args], text=True,
            env=dict(os.environ, GIT_AUTHOR_DATE=date,
                     GIT_COMMITTER_DATE=date),
        ).strip()

    git("init", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.com")
    for index in range(130):
        git("commit", "--allow-empty", "-m", f"commit {index}",
            seconds=2 * index)
        if index == 0:
            git("checkout", "-b", "topic")
            git("commit", "--allow-empty", "-m", "topic work", seconds=1)
            git("checkout", "main")
        if index == 5:
            early = git("rev-parse", "HEAD")
        if index == head_index:
            head = git("rev-parse", "HEAD")
        if index == 77:
            git("merge", "--no-ff", "topic", "-m", "merge topic", seconds=155)
            merge = git("rev-parse", "HEAD")
    git("checkout", "-b", "sparse", early)
    git("commit", "--allow-empty", "-m", "late sparse commit", seconds=260)
    git("checkout", "--detach", head)
    expected = git("log", "--all", "--date-order", "--format=%H").splitlines()
    app = QApplication.instance() or QApplication([])
    window = HistoryWindow("repo")
    window.show()
    app.processEvents()

    def continuation(oid, direction):
        bubble = next(item for item in window.scene.items()
                      if isinstance(item, CommitBubble)
                      and item.commit.oid == oid)
        return next((
            tip_x - x for x, y, side, tip_x, _ in window.view.continuations
            if (x, y, side) == (bubble.x(), bubble.y(), direction)
        ), None)

    start = expected.index(head) - 5
    stop = start + 40
    assert [commit.oid for commit in window.commits] == expected[start:stop]
    subject = next(item for item in window.text_items
                   if item.toPlainText() == f"commit {head_index}")
    assert subject.font().bold()
    assert subject.defaultTextColor().name() == "#b42318"
    assert window.newer_button.arrowType() == Qt.ArrowType.UpArrow
    assert window.more_button.arrowType() == Qt.ArrowType.DownArrow
    assert continuation(expected[start], -1) == 0
    assert continuation(expected[stop - 1], 1) == 0
    assert continuation(merge, 1) == 10
    assert len(window.view.crossings) == 1
    window.resize(1100, 580)
    app.processEvents()
    endpoint = window.commits[0]
    window.set_endpoint(endpoint)
    scrollbar = window.view.verticalScrollBar()
    scrollbar.setValue(300)
    scroll = scrollbar.value()
    while start:
        assert window.newer_button.isEnabled()
        previous_first = expected[start]
        added = min(start, 40)
        start -= added
        scroll += added * window.row_height
        QTest.mouseClick(window.newer_button, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert [commit.oid for commit in window.commits] == (
            expected[start:stop]
        )
        assert continuation(previous_first, -1) is None
        assert scrollbar.value() == scroll
        assert window.endpoint is endpoint
    assert not window.newer_button.isEnabled()
    assert continuation(expected[0], -1) is None

    while stop < len(expected):
        assert window.more_button.isEnabled()
        previous_last = expected[stop - 1]
        stop = min(stop + 40, len(expected))
        QTest.mouseClick(window.more_button, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert [commit.oid for commit in window.commits] == expected[:stop]
        bubbles = [item for item in window.scene.items()
                   if isinstance(item, CommitBubble)]
        assert len(bubbles) == stop
        assert continuation(previous_last, 1) is None
        assert window.endpoint is endpoint
        assert scrollbar.value() == scroll
    assert not window.more_button.isEnabled()
    assert not window.view.crossings
    assert continuation(merge, 1) is None
    assert continuation(expected[-1], 1) is None
    window.close()


@pytest.mark.parametrize("load_parent", [False, True])
def test_branch_line_fades_at_both_viewport_edges(monkeypatch, load_parent):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QApplication
    from pydifftools.git_gd_history import HistoryCommit, HistoryWindow

    date = "2026-09-17T12:00:00"
    commits = [HistoryCommit("new", ["old"], date, "New", lane=1)]
    commits.extend(HistoryCommit(str(i), [], date, f"Commit {i}")
                   for i in range(35))
    if load_parent:
        commits.append(HistoryCommit("old", [], date, "Old", lane=1))
    app = QApplication.instance() or QApplication([])
    window = HistoryWindow("repo", commits)
    window.show()
    app.processEvents()
    view = window.view
    view.verticalScrollBar().setValue(round(7 * window.row_height))
    app.processEvents()

    def check_edges():
        x = view.mapFromScene(QPointF(50, 0)).x()
        pixmap = view.viewport().grab()
        pixels = pixmap.toImage()
        scale = pixmap.devicePixelRatio()

        def pixel(dx, y):
            return pixels.pixelColor(round((x + dx) * scale),
                                     round(y * scale))

        bottom = view.viewport().height() - 1
        assert pixel(0, bottom // 2) == QColor("#d47824")
        for y in (6, bottom - 6):
            # The wide part of the 50%-opaque arrow extends past the shaft.
            assert 175 < pixel(2, y).green() < 220

    check_edges()
    window.resize(1100, 570)
    app.processEvents()
    check_edges()
    window.close()


@pytest.mark.parametrize("show_moves", [False, True])
def test_history_clicks_and_endpoint(monkeypatch, show_moves):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from pydifftools import git_gd_history as history

    app = QApplication.instance() or QApplication([])
    first = history.HistoryCommit("a" * 40, [], "2026-09-17", "first")
    second = history.HistoryCommit(
        "b" * 40, [first.oid], "2026-09-18", "second", tags=["v1"]
    )
    calls = []
    monkeypatch.setattr(
        history, "build_entries",
        lambda args: (calls.append(args) or args, []),
    )
    window = history.HistoryWindow(
        "repo", [second, first], show_moves=show_moves,
    )
    title = "gd --show-moves" if show_moves else "gd"
    window.show()
    app.processEvents()
    bubble = next(item for item in window.scene.items()
                  if isinstance(item, history.CommitBubble)
                  and item.commit is first)
    assert first.oid in bubble.toolTip()
    QTest.mouseClick(window.view.viewport(), Qt.MouseButton.LeftButton,
                     pos=window.view.mapFromScene(bubble.scenePos()))
    assert calls[-1] == [first.oid]
    assert window.diff_windows[-1].windowTitle() == f"{title} aaaaaa"
    assert window.diff_windows[-1].show_moves is show_moves
    # Messages and badge labels survive construction and open the same view.
    for label in ("first", "v1"):
        text = next(item for item in window.text_items
                    if item.toPlainText() == label)
        QTest.mouseClick(
            window.view.viewport(), Qt.MouseButton.LeftButton,
            pos=window.view.mapFromScene(text.sceneBoundingRect().center()),
        )
        assert calls[-1] == [first.oid if label == "first" else second.oid]
    window.set_endpoint(second)
    window.open_commit(first)
    assert calls[-1] == [first.oid, second.oid]
    assert window.diff_windows[-1].windowTitle() == f"{title} aaaaaa v1"
    assert window.diff_windows[-1].show_moves is show_moves
    window.set_endpoint(None)
    window.open_commit(second)
    assert calls[-1] == [second.oid]
    assert window.diff_windows[-1].windowTitle() == f"{title} v1"
    for diff in window.diff_windows:
        diff.close()
    window.close()


@pytest.mark.parametrize("args", [[], ["--show-moves"]])
def test_tree_launches_history(monkeypatch, args):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from pydifftools import command_line, git_gd, git_gd_history

    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(QApplication, "exec", lambda self: 0)
    monkeypatch.setattr(git_gd, "repo_name", lambda: "repo")
    window = Mock()
    factory = Mock(return_value=window)
    monkeypatch.setattr(git_gd_history, "HistoryWindow", factory)
    command_line.main(["tree", *args])
    factory.assert_called_once_with("repo", show_moves=bool(args))
    window.show.assert_called_once()
    assert app is not None


@pytest.mark.parametrize("args", [[], ["HEAD"]])
def test_gd_launches_review(monkeypatch, args):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from pydifftools import git_gd, git_gd_qt

    monkeypatch.setattr(git_gd, "repo_name", lambda: "repo")
    monkeypatch.setattr(git_gd, "build_entries", lambda args: (args, []))
    calls = []
    monkeypatch.setattr(
        git_gd_qt, "launch_review",
        lambda *args, **kwargs: calls.append((args, kwargs)) or 0,
    )
    assert main(args) == 0
    assert calls == [(
        ("repo", args, []), {"command_args": args, "show_moves": False},
    )]


def test_numstat_handles_multiple_paths(monkeypatch):
    from pydifftools import git_gd

    calls = []
    monkeypatch.setattr(git_gd, "git_bytes",
                        lambda args: calls.append(args) or b"2\t1\tx\0")
    assert numstat_for_paths(["a", "b"], ["old", "new"]) == (2, 1)
    assert calls[-1][-3:] == ["--", "old", "new"]
    monkeypatch.setattr(git_gd, "git_bytes", lambda args: b"-\t-\tx\0")
    assert numstat_for_paths(["a", "b"], ["image"]) == (None, None)
