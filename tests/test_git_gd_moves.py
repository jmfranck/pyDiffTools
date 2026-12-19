import json
from itertools import permutations
import os
from pathlib import Path
import shlex
import shutil
import subprocess

import pytest

from pydifftools import command_line, git_gd, git_gd_qt
from pydifftools.git_gd_moves import (
    annotate_moves, render, strip_markers, write_back,
)
from pydifftools.word_merge import merge_texts


STAYED = (
    "# Heading\n\n"
    "North east south west up down left right front back.\n"
)
MOVED = (
    "Alpha bravo charlie delta echo foxtrot golf "
    "[with words hotel indigo juliet kilo lima mike.\n"
)


@pytest.mark.parametrize("backwards", [False, True])
def test_annotate_moves_preserves_text_and_marks_both_ends(backwards):
    original = MOVED.replace("with words", "old words").rstrip("\n")
    edited = MOVED.replace("echo foxtrot", "echo\nfoxtrot")
    base = original + "\n\n" + STAYED
    new = STAYED + "\n" + edited
    if backwards:
        base = STAYED + "\n" + original + "\n"
        new = edited + "\n" + STAYED
    (left, _), (right, ends), balanced = annotate_moves(base, new, "markdown")
    source = f"[{original} →m00]"
    target = "[m00→ " + original.replace("echo foxtrot", "echo\nfoxtrot") + "]"
    assert source in left and target in left
    assert (left.index(target) < left.index(source)) == backwards
    assert f"[m00→ {edited.rstrip()}]" in right and "[→m00]" in right
    assert (right.index("[m00→ ") < right.index("[→m00]")) == backwards
    assert balanced == {0: False}
    # mfs --within-moves relies on the right pane keeping the line numbers.
    assert right.count("\n") == new.count("\n")
    properties = [
        dict(lnum=line, col=col, id=id_, length=width)
        for _, id_, line, col, width in ends
    ]
    assert strip_markers(right.encode(), properties, balanced) == new.encode()


def test_destination_precedes_adjacent_move_source_in_both_panes():
    first = "Alpha beta gamma delta epsilon zeta eta theta."
    second = "Orange purple blue yellow white green black gray."
    tail = "# Last section\n\nJanuary March April May June July August.\n"
    base = first + "\n\n" + STAYED + "\n" + second + "\n\n" + tail
    new = STAYED + "\n" + first + "\n\n" + tail + "\n" + second + "\n"
    (left, _), (right, _), _ = annotate_moves(base, new, "markdown")
    assert f"[m00→ {first}]\n\n[{second} →m01]" in left
    assert f"[m00→ {first}][→m01]\n\n" in right


def test_exact_short_heading_moved_past_prose_in_both_tools():
    heading = "### Water\n\n"
    prose = (
        "Several clear sentences discuss how the samples were prepared.\n"
        "The first controlled experiment quantifies water density.\n\n"
    )
    start = "# Results\n\n"
    end = "### Next\n\nThis text stays at the end.\n"
    base = start + heading + prose + end
    local = start + prose + heading + end
    remote_prose = prose.replace("first controlled", "second controlled")
    merged = (
        start + "<<<<<<< local\n" + prose + heading
        + "||||||| base\n" + heading + prose
        + "=======\n" + heading + remote_prose + ">>>>>>> remote\n" + end
    )

    (left, _), (right, ends), balanced = annotate_moves(
        base, local, "markdown",
    )
    assert "[### Water →m00]" in left
    assert "[m00→ ### Water]" in left and "[m00→ ### Water]" in right
    assert "[→m00]" in right
    properties = [
        dict(lnum=line, col=col, id=id_, length=width)
        for _, id_, line, col, width in ends
    ]
    assert strip_markers(right.encode(), properties, balanced) == (
        local.encode()
    )

    proposal = merge_texts(base, local, start + heading + remote_prose + end,
                           merged=merged)
    assert proposal == (
        start + "[L →m00]\n\n" + remote_prose
        + "[L m00→ ### Water]\n\n" + end
    )


def test_prose_added_above_a_stationary_heading_is_not_a_move():
    before = "# Results\n\n### Water\n\nExisting prose.\n"
    after = before.replace("### Water", "New opening paragraph.\n\n### Water")
    assert annotate_moves(before, after, "markdown") == (
        (before, []), (after, []), {},
    )


@pytest.mark.parametrize("wrapper", [("<!--", "-->"), ("<JFcom>", "</JFcom>")])
@pytest.mark.parametrize("rewrite_opening", [False, True])
def test_move_destination_is_the_passage_not_its_quotation(
    wrapper, rewrite_opening,
):
    opening = "some stuff describes the original samples"
    rest = (
        "followed by a detailed treatment of the theory and its "
        "validation today."
    )
    passage = opening + " " + rest
    moved = ("revised0 revised1 revised2 revised3 revised4 revised5 " + rest
             if rewrite_opening else passage)
    sections = [
        f"### Section {i}\n\n"
        + " ".join(f"word{i}{j:02}" for j in range(12)) + ".\n\n"
        for i in range(6)
    ]
    quote = f"{wrapper[0]} See {opening} below. {wrapper[1]}"
    base = sections[0] + passage + "\n\n" + "".join(sections[1:])
    local = (
        "".join(sections[:3]) + quote + "\n\n" + "".join(sections[3:5])
        + moved + "\n\n" + sections[5]
    )
    _, (right, ends), balanced = annotate_moves(base, local, "markdown")
    assert quote in right
    destination = rest if rewrite_opening else passage
    assert f"[m00→ {destination}]" in right
    properties = [
        dict(lnum=line, col=col, id=id_, length=width)
        for _, id_, line, col, width in ends
    ]
    assert strip_markers(right.encode(), properties, balanced) == (
        local.encode()
    )
    remote = base.replace("validation today", "confirmation today")
    proposal = merge_texts(base, local, remote)
    assert quote in proposal
    assert f"[L m00→ {destination.split('validation')[0]}" in proposal
    assert "[R-validation][R+confirmation]" in proposal


@pytest.mark.parametrize("order", tuple(permutations(range(4))))
def test_one_sided_section_reorders_preserve_content(order):
    sections = [
        f"### {letter}\n\n"
        + " ".join(f"{letter}{i:02}" for i in range(10)) + ".\n\n"
        for letter in "ABCD"
    ]
    ending = "### End\n\nStable closing content stays right here.\n"
    base = "# Start\n\n" + "".join(sections) + ending
    edited = "# Start\n\n" + "".join(sections[i] for i in order) + ending
    assert merge_texts(base, edited, base).split() == edited.split()
    assert merge_texts(base, base, edited).split() == edited.split()
    _, (right, ends), balanced = annotate_moves(base, edited, "markdown")
    properties = [
        dict(lnum=line, col=col, id=id_, length=width)
        for _, id_, line, col, width in ends
    ]
    assert strip_markers(right.encode(), properties, balanced) == (
        edited.encode()
    )


def test_show_moves_dispatch(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(git_gd, "build_entries", lambda args: (
        calls.append(args) or (["HEAD"], [])
    ))
    monkeypatch.setattr(git_gd, "repo_name", lambda: "repo")
    monkeypatch.setattr(git_gd_qt, "launch_review", lambda *a, **kw: (
        calls.append(kw) or 0
    ))
    args = ["HEAD", "--show-moves", "--", "--show-moves"]
    command_line.main(["gd", *args])
    assert calls == [
        ["HEAD", "--", "--show-moves"],
        {"command_args": args, "show_moves": True},
    ]
    assert git_gd.main(["--terminal", "--show-moves"]) == 2
    assert "requires GVim" in capsys.readouterr().err


@pytest.mark.skipif(shutil.which("vim") is None, reason="needs Vim")
@pytest.mark.parametrize("mode", ["worktree", "rename", "revisions"])
@pytest.mark.parametrize(
    "action", ["edit", "external", "markers", "unchanged"],
)
def test_git_move_preview_writeback(tmp_path, monkeypatch, mode, action):
    monkeypatch.chdir(tmp_path)

    def git(*args):
        return subprocess.run(
            ["git", "-c", "user.name=Test", "-c",
             "user.email=test@example.com", *args],
            check=True, capture_output=True,
        )

    git("init", "-q")
    intro = "These stable words explain the water near an interface.\n\n"
    base = intro.replace("water near", "water\nnear") + MOVED + "\n" + STAYED
    new = intro + STAYED + "\n" + MOVED.rstrip("\n")
    old_path = Path("old name.md")
    old_path.write_text(base)
    git("add", str(old_path))
    git("commit", "-qm", "base")
    path = old_path
    if mode == "rename":
        path = Path("new name.md")
        old_path.rename(path)
    path.write_text(new)
    if mode == "rename":
        git("add", "-A")
    elif mode == "revisions":
        git("commit", "-qam", "new")
        path.write_text("unrelated working copy\n")

    editor = tmp_path / "gvim"
    commands = [
        "call writefile(readfile(argv(0)), 'opened-left')",
        "call writefile(readfile(argv(1)), 'opened-right')",
        "call writefile([string(len(getmatches()))], 'highlight-right')",
        "1wincmd w",
        "call writefile([string(len(getmatches()))], 'highlight-left')",
        "call writefile([maparg('<C-f>s', 'n')], 'map-left')",
        "2wincmd w",
        "call writefile([maparg('<C-f>s', 'n')], 'map-right')",
    ]
    if action == "edit":
        commands.extend([
            "call search('with words')", "normal! ea revised", "w",
            "call writefile(getline(1, '$'), 'refreshed-right')",
            f"call writefile(readfile({str(path)!r}, 'b'), 'live-file', 'b')",
        ])
    if action == "external":
        # Like cpb's linter: rewrite the real file while GVim is open.
        commands.extend([
            "let s:real = json_decode(join(readfile(fnamemodify(argv(1),"
            " ':p:h:h') . '/state.json'))).new_path",
            "call writefile(split(substitute(join(readfile(s:real, 'b'),"
            " \"\\n\"), 'with words', 'with linted words', ''), \"\\n\","
            " 1), s:real, 'b')",
            "for i in range(100) | if search('linted', 'nw') | break | endif"
            " | sleep 100m | endfor",
            "call writefile(getline(1, '$'), 'refreshed-right')",
        ])
    if action == "markers":
        commands.extend([
            "1wincmd w", "call search('→m00]')", "normal dS",
            r"call search('\[m00→')", "normal dS", "w",
            "call writefile(readfile(argv(0)), 'after-left-dS')", "2wincmd w",
            r"call search('\[→m00')", "normal dS",
            r"call search('\[m00→')", "normal dS", "w",
            "call writefile(readfile(argv(1)), 'after-dS')",
        ])
    commands.append("qa!")
    actions = tmp_path / "actions.vim"
    actions.write_text("scriptencoding utf-8\n" + "\n".join(commands) + "\n")
    real_gvim = os.environ.get("PYDIFFTOOLS_TEST_GVIM")
    editor.write_text(
        "#!/bin/sh\n"
        "diff=$1; foreground=$2; script=$4; shift 4\n"
        + (f"exec {shlex.quote(real_gvim)} " if real_gvim else "exec vim -Es ")
        + '-N -u NONE -i NONE "$diff" "$foreground" -S "$script" '
        + "-S " + shlex.quote(str(actions))
        + ' "$@"\n',
    )
    editor.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    entry = git_gd.DiffEntry(
        str(path), 1, 1, status="R080" if mode == "rename" else "M",
        old_path=str(old_path), new_path=str(path),
    )
    diff_args = {
        "worktree": [], "rename": ["--cached"], "revisions": ["HEAD~", "HEAD"],
    }[mode]
    cmd = git_gd.build_difftool_command(diff_args, entry, show_moves=True)
    cmd[2] = cmd[2].replace("result=$?; ", 'result=$?; cp "$REMOTE" seen; ')
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr + result.stdout
    assert Path("opened-left").read_text() == (
        intro + "[" + MOVED.rstrip() + " →m00]\n\n" + STAYED
        + "\n[m00→ " + MOVED.rstrip() + "]\n"
    )
    assert "[m00→ " in Path("opened-right").read_text()
    assert "[→m00]" in Path("opened-right").read_text()
    assert Path("highlight-left").read_text() == "2\n"
    assert Path("highlight-right").read_text() == "2\n"
    for pane in ("left", "right"):
        assert "ForwardSearch()" in Path(f"map-{pane}").read_text()
    expected = {
        "edit": new.replace("with words", "with revised words"),
        "external": new.replace("with words", "with linted words"),
    }.get(action, new)
    assert Path("seen").read_text() == expected
    if action == "edit":
        # Saving refreshes the panes and the file before GVim exits.
        refreshed = Path("refreshed-right").read_text()
        assert "[m00→ " in refreshed and "[→m00]" in refreshed
        assert "with revised words" in refreshed
        if mode != "revisions":
            assert Path("live-file").read_text() == expected
    if action == "external":
        refreshed = Path("refreshed-right").read_text()
        assert "[m00→ " in refreshed and "with linted words" in refreshed
    if action == "markers":
        assert Path("after-left-dS").read_text() == (
            intro + MOVED + "\n" + STAYED + "\n" + MOVED
        )
        assert Path("after-dS").read_text() == new + "\n"
    if mode == "revisions":
        assert path.read_text() == "unrelated working copy\n"
    else:
        assert path.read_text() == expected


def test_mfs_within_moves_targets_the_real_file(tmp_path, monkeypatch):
    real = tmp_path / "notes.md"
    current = (STAYED + "\n" + MOVED).encode()
    real.write_bytes(current)
    tmp = tmp_path / "pydifft-gd-moves-x"
    (tmp / "new").mkdir(parents=True)
    (tmp / "base").write_bytes((MOVED + "\n" + STAYED).encode())
    (tmp / "state.json").write_text(json.dumps({"new_path": str(real)}))
    render(tmp, current)
    assert "[m00→ " in (tmp / "new" / "notes.md").read_text()
    sent = []

    def unavailable(*args, **kwargs):
        raise command_line.ForwardSearchUnavailable(args[0])

    monkeypatch.setattr(command_line, "directory_port", unavailable)
    monkeypatch.setattr(command_line, "send_forward_search",
                        lambda address, text: sent.append(json.loads(text)))
    command_line.main([
        "mfs", "--within-moves", "4", str(tmp / "new" / "notes.md"),
    ])
    assert sent == [{"source": str(real.resolve()), "line": 4}]
    with pytest.raises(RuntimeError, match="not the right pane"):
        command_line.mfs(4, str(real), within_moves=True)


def test_save_from_a_stale_pane_goes_to_a_recovery_file(tmp_path):
    real = tmp_path / "notes.md"
    current = (STAYED + "\n" + MOVED).encode()
    real.write_bytes(current)
    tmp = tmp_path / "pydifft-gd-moves-x"
    (tmp / "new").mkdir(parents=True)
    (tmp / "base").write_bytes((MOVED + "\n" + STAYED).encode())
    (tmp / "state.json").write_text(json.dumps({"new_path": str(real)}))
    render(tmp, current)
    # cpb lints the file, and the watcher renders generation 2 ...
    linted = current.replace(b"North", b"Linted north")
    real.write_bytes(linted)
    render(tmp, linted)
    preview = (tmp / "preview").read_bytes()
    # ... but GVim saves edits made to generation 1.
    right = tmp / "new" / "notes.md"
    right.write_bytes(preview.replace(b"Heading", b"Stale heading"))
    with pytest.raises(SystemExit, match="Saved your edits in") as caught:
        write_back(tmp, 1)
    recovery = Path(str(caught.value).rsplit(" ", 1)[1])
    try:
        assert b"Stale heading" in recovery.read_bytes()
    finally:
        recovery.unlink()
    assert real.read_bytes() == linted
    assert right.read_bytes() == preview
    assert write_back(tmp) is False
