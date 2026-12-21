"""Helpers behind ``pydifft gd``.

Install the matching git alias automatically with::

    pydifft --add_to_git gd

or manually with::

    git config --global alias.gd '!f() { pydifft gd "$@"; }; f'

This command shells out to ``git difftool --tool=mygvim``, so keep
``difftool.mygvim.cmd`` configured in your git config.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .command_registry import register_command

DIFFTOOL_NAME = "mygvim"
RENAME_DIFFTOOL_NAME = "pydifft-gd-rename"
IMAGE_DIFFTOOL_NAME = "pydifft-gd-image"
RASTER_IMAGE_SUFFIXES = frozenset(
    {
        ".bmp",
        ".gif",
        ".jpeg",
        ".jpg",
        ".png",
        ".tif",
        ".tiff",
        ".webp",
    }
)
# Vector images are rasterized to a temporary PNG by git_gd_image, then
# compared like a raster image unless the user moves them to the text
# section (DiffEntry.as_text).
VECTOR_IMAGE_SUFFIXES = frozenset({".pdf", ".svg"})


@dataclass
class DiffEntry:
    path: str
    added: int | None
    deleted: int | None
    seen: bool = False
    status: str = ""
    old_path: str | None = None
    new_path: str | None = None
    rgb_score: float | None = None
    alpha_score: float | None = None
    image_score_error: str | None = None
    # set when the user moves a vector image to the text section
    as_text: bool = False

    @property
    def total(self) -> int:
        if self.added is None or self.deleted is None:
            return -1
        return self.added + self.deleted

    @property
    def is_rename(self) -> bool:
        return (
            self.status.startswith("R")
            and self.old_path is not None
            and self.new_path is not None
        )

    @property
    def rename_score(self) -> int | None:
        if not self.is_rename:
            return None
        try:
            return int(self.status[1:])
        except ValueError:
            return None

    @property
    def is_exact_rename(self) -> bool:
        return self.rename_score == 100

    @property
    def diff_paths(self) -> list[str]:
        if self.is_rename:
            assert self.old_path is not None
            assert self.new_path is not None
            return [self.old_path, self.new_path]
        return [self.path]

    @property
    def display_path(self) -> str:
        if not self.is_rename:
            return self.path
        assert self.old_path is not None
        assert self.new_path is not None
        if self.is_exact_rename:
            return f"{self.old_path} → {self.new_path}"
        return f"{self.old_path}\n  → {self.new_path}"

    @property
    def has_multiline_display_path(self) -> bool:
        return "\n" in self.display_path


def git_bytes(args: Sequence[str]) -> bytes:
    return subprocess.run(
        ["git", *args], check=True, capture_output=True
    ).stdout


def diff_args_with_renames(diff_args: Sequence[str]) -> list[str]:
    for arg in diff_args:
        if (
            arg == "-M"
            or arg.startswith("-M")
            or arg == "--find-renames"
            or arg.startswith("--find-renames=")
            or arg == "--no-renames"
        ):
            return list(diff_args)
    return [*diff_args, "--find-renames"]


def changed_entries(
    diff_args: Sequence[str], pathspec: Sequence[str]
) -> list[DiffEntry]:
    # {{{ read status and rename pairs without filtering away rename sources
    cmd = ["diff", "--name-status", "-z", *diff_args_with_renames(diff_args)]
    data = git_bytes(cmd)
    fields = [x for x in data.split(b"\x00") if x]
    entries: list[DiffEntry] = []
    idx = 0
    while idx < len(fields):
        status = os.fsdecode(fields[idx])
        idx += 1
        if status.startswith(("R", "C")):
            old_path = os.fsdecode(fields[idx])
            new_path = os.fsdecode(fields[idx + 1])
            idx += 2
            if status.startswith("C"):
                entries.append(
                    DiffEntry(path=new_path, added=0, deleted=0, status=status)
                )
                continue
            entries.append(
                DiffEntry(
                    path=new_path,
                    added=0,
                    deleted=0,
                    status=status,
                    old_path=old_path,
                    new_path=new_path,
                )
            )
        else:
            path = os.fsdecode(fields[idx])
            idx += 1
            entries.append(
                DiffEntry(path=path, added=0, deleted=0, status=status)
            )
    # }}}
    if not pathspec:
        return entries
    # {{{ select entries touching the requested paths
    cmd = ["diff", "--name-only", "-z", *diff_args_with_renames(diff_args)]
    if pathspec:
        cmd += ["--", *pathspec]
    data = git_bytes(cmd)
    scoped_paths = {os.fsdecode(x) for x in data.split(b"\x00") if x}

    return [
        entry
        for entry in entries
        if any(path in scoped_paths for path in entry.diff_paths)
    ]
    # }}}


def changed_paths(
    diff_args: Sequence[str], pathspec: Sequence[str]
) -> list[str]:
    return [entry.path for entry in changed_entries(diff_args, pathspec)]


# also used by: git_gd_qt.py and tests/test_git_gd_history.py.
def numstat_for_paths(diff_args: Sequence[str], paths: Sequence[str]):
    cmd = [
        "diff",
        "--numstat",
        "-z",
        *diff_args_with_renames(diff_args),
        "--",
        *paths,
    ]
    data = git_bytes(cmd)
    if not data:
        return (0, 0)
    first = data.split(b"\t", 2)
    if len(first) < 2:
        return (0, 0)
    try:
        added = int(first[0])
    except ValueError:
        added = None
    try:
        deleted = int(first[1])
    except ValueError:
        deleted = None
    return (added, deleted)


def numstat_for_path(diff_args: Sequence[str], path: str):
    return numstat_for_paths(diff_args, [path])


def configured_difftool_command(tool_name: str = DIFFTOOL_NAME) -> str | None:
    tool_cmd = subprocess.run(
        ["git", "config", "--get", f"difftool.{tool_name}.cmd"],
        capture_output=True,
        text=True,
    )
    if tool_cmd.returncode != 0:
        return None
    return tool_cmd.stdout.strip() or None


def is_image_entry(entry: DiffEntry) -> bool:
    """Return whether *entry* belongs in the image section.

    Every path must be a raster or vector image, and a vector image that
    the user moved to the text section no longer counts.
    """

    return not entry.as_text and all(
        Path(path).suffix.lower()
        in RASTER_IMAGE_SUFFIXES | VECTOR_IMAGE_SUFFIXES
        for path in entry.diff_paths
    )


def _build_image_difftool_command(
    diff_args: Sequence[str], entry: DiffEntry, helper_args: Sequence[str]
) -> list[str]:
    helper_cmd = " ".join(
        [
            shlex.quote(sys.executable),
            "-m",
            "pydifftools.git_gd_image",
            *[shlex.quote(arg) for arg in helper_args],
            '"$LOCAL"',
            '"$REMOTE"',
        ]
    )
    return [
        "git",
        "-c",
        f"difftool.{IMAGE_DIFFTOOL_NAME}.cmd={helper_cmd}",
        "difftool",
        f"--tool={IMAGE_DIFFTOOL_NAME}",
        "--no-prompt",
        "--find-renames",
        *diff_args,
        "--",
        *entry.diff_paths,
    ]


# also used by: tests/cli/test_commands.py.
def build_image_difftool_command(
    diff_args: Sequence[str], entry: DiffEntry
) -> list[str]:
    """Build a Git difftool invocation for the private Qt image viewer."""

    return _build_image_difftool_command(
        diff_args, entry, [f"--title={entry.display_path}"]
    )


# also used by: tests/cli/test_commands.py.
def build_image_score_command(
    diff_args: Sequence[str], entry: DiffEntry
) -> list[str]:
    """Build a Git command that prints aligned image difference scores."""

    return _build_image_difftool_command(diff_args, entry, ["--score"])


# also used by: tests/test_git_gd_qt.py via its imported name in git_gd_qt.
def run_image_score(
    diff_args: Sequence[str], entry: DiffEntry
) -> tuple[float, float]:
    command = build_image_score_command(diff_args, entry)
    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        completed.check_returncode()
    output_lines = [line for line in completed.stdout.splitlines() if line]
    if not output_lines:
        raise ValueError("image score helper produced no output")
    result = json.loads(output_lines[-1])
    return float(result["rgb"]), float(result["alpha"])


# also used by: tests/test_git_gd_terminal.py.
def build_difftool_command(
    diff_args: Sequence[str],
    entry: DiffEntry,
    tool_cmd: str | None = None,
    *,
    show_moves: bool = False,
) -> list[str]:
    tool_name = DIFFTOOL_NAME
    prefix = ["git"]
    tool_options = []
    if show_moves and entry.status not in ("A", "D"):
        if tool_cmd is None:
            tool_cmd = configured_difftool_command()
        fallback = tool_cmd or 'gvim -d -f -- "$LOCAL" "$REMOTE"'
        if entry.is_rename:
            fallback = f'MERGED="$REMOTE"; {fallback}'
        tool_name = "pydifft-gd-moves"
        prefix.extend([
            "-c",
            f"difftool.{tool_name}.cmd="
            f"{shlex.quote(sys.executable)} -m pydifftools.git_gd_moves "
            '"$LOCAL" "$REMOTE"; result=$?; '
            f'if [ "$result" -eq 125 ]; then {fallback}\n'
            'else exit "$result"; fi',
        ])
        tool_options.append("--trust-exit-code")
    elif entry.status == "A" and len(diff_args) <= 1:
        if tool_cmd is None:
            tool_cmd = configured_difftool_command()
        if tool_cmd is not None:
            # {{{ turn the configured gvim diff invocation into a file open
            # Added files have no meaningful left side.  Retain wrapper and
            # foreground options, but remove diff mode and Git's side
            # variables.
            command = []
            for argument in shlex.split(tool_cmd):
                if argument == "-d" or any(
                    variable in argument
                    for variable in ("$LOCAL", "$REMOTE", "$MERGED")
                ):
                    continue
                command.append(argument)
            if command:
                command[0] = os.path.expanduser(command[0])
                return [*command, entry.path]
            # }}}
    elif entry.is_rename:
        if tool_cmd is None:
            tool_cmd = configured_difftool_command()
        if tool_cmd is not None:
            tool_name = RENAME_DIFFTOOL_NAME
            prefix.extend(
                [
                    "-c",
                    (
                        f"difftool.{tool_name}.cmd="
                        f'MERGED="$REMOTE"; {tool_cmd}'
                    ),
                ]
            )

    return [
        *prefix,
        "difftool",
        f"--tool={tool_name}",
        "--no-prompt",
        *tool_options,
        "--find-renames",
        *diff_args,
        "--",
        *entry.diff_paths,
    ]


def repo_name() -> str:
    top = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return Path(top).name


# also used by: git_gd_history.py and tests/cli/test_commands.py.
def build_entries(argv: Sequence[str]):
    # {{{ separate Git options/revisions from file filters
    if "--" in argv:
        split_idx = argv.index("--")
        diff_args = list(argv[:split_idx])
        pathspec = list(argv[split_idx + 1:])
    else:
        diff_args, pathspec = list(argv), []
    # }}}
    entries = changed_entries(diff_args, pathspec)
    for entry in entries:
        if is_image_entry(entry):
            entry.added = entry.deleted = None
        elif entry.status not in ("A", "D"):
            # -1 marks text statistics that will be filled by the Qt worker.
            # Real binary results use None, so the table can distinguish them.
            entry.added = entry.deleted = -1
    entries.sort(key=diff_entry_sort_key)
    return diff_args, entries


def diff_entry_sort_key(entry: DiffEntry):
    """Keep text, image, and other binary entries in useful groups."""

    group = 1 if is_image_entry(entry) else 0
    if entry.status in ("A", "D"):
        return (group, 0, entry.path)
    if is_image_entry(entry):
        score = entry.rgb_score if entry.rgb_score is not None else -1.0
        return (group, 1, -score, entry.path)
    if entry.added == -1 and entry.deleted == -1:
        return (group, 1, 0, 0, 0, entry.path)
    if entry.added is not None and entry.deleted is not None:
        return (
            group,
            1,
            -(entry.added + entry.deleted),
            -entry.added,
            -entry.deleted,
            entry.path,
        )
    return (group, 2, entry.path)


# also used by: tests/test_git_gd_terminal.py.
def main(argv: Sequence[str]) -> int:
    # Only consume our flag before Git's pathspec separator.
    args = list(argv)
    option_end = args.index("--") if "--" in args else len(args)
    terminal = "--terminal" in args[:option_end]
    show_moves = "--show-moves" in args[:option_end]
    if terminal and show_moves:
        print("gd: --show-moves requires GVim", file=sys.stderr)
        return 2
    args = [
        arg for arg in args[:option_end]
        if arg not in ("--terminal", "--show-moves")
    ] + args[option_end:]
    try:
        diff_args, entries = build_entries(args)
        name = repo_name()
    except subprocess.CalledProcessError as exc:
        if isinstance(exc.stderr, bytes):
            sys.stderr.buffer.write(exc.stderr)
        elif exc.stderr:
            sys.stderr.write(exc.stderr)
        return exc.returncode
    if terminal:
        from .git_gd_terminal import launch_review

        return launch_review(name, diff_args, entries)
    try:
        from .git_gd_qt import launch_review
    except ModuleNotFoundError as exc:
        if exc.name and exc.name.startswith("PySide6"):
            raise RuntimeError(
                "pydifft gd requires PySide6. Install PySide6, then rerun "
                "the command."
            ) from exc
        raise
    return launch_review(
        name, diff_args, entries, command_args=argv, show_moves=show_moves,
    )


# also used by: command_line.py's registered command dispatcher.
@register_command(
    "review changed files in a Qt table before launching git difftool",
    "review changed files in a Qt table before launching git difftool\n\n"
    "With no arguments, review unstaged changes, like git diff.\n"
    "Add --terminal for a colored terminal picker and Vim diffs;\n"
    "images and binary files are skipped in terminal mode.\n"
    "Add --show-moves for paired move markers in both GVim panes.\n"
    "Use pydifft tree to browse Git history.\n\n"
    "Install the matching git alias automatically with:\n"
    "  pydifft --add_to_git gd\n\n"
    "or add it yourself with:\n"
    "  git config --global alias.gd '!f() { pydifft gd \"$@\"; }; f'\n\n"
    "This command shells out to git difftool --tool=mygvim, so keep\n"
    "difftool.mygvim.cmd configured in your git config.",
    help={
        "terminal": "Use a terminal picker and Vim; skip images/binaries.",
        "show_moves": "Mark moved text in both GVim panes.",
    },
)
def gd(arguments, terminal=False, show_moves=False):
    """Mirror ``git_gd_qt.py``."""

    return_code = main([
        *(["--terminal"] if terminal else []),
        *(["--show-moves"] if show_moves else []),
        *arguments,
    ])
    if return_code != 0:
        raise SystemExit(return_code)


@register_command(
    "browse Git history across all branches",
    "Browse commits around HEAD across all branches.\n"
    "Use the up and down arrows to load up to 40 newer or older\n"
    "commits at a time in date order.\n"
    "Click a commit to compare it with the working directory;\n"
    "right-click to copy its hash or choose a comparison endpoint.\n\n"
    "Run pydifft --add_to_git tree to install the git tree alias.",
    help={"show_moves": "Show move markers in GVim for opened comparisons."},
)
def tree(show_moves=False):
    """Open the history browser."""
    try:
        from PySide6.QtWidgets import QApplication
        from .git_gd_history import HistoryWindow

        app = QApplication.instance() or QApplication(sys.argv)
        window = HistoryWindow(repo_name(), show_moves=show_moves)
        window.show()
        return_code = app.exec()
    except subprocess.CalledProcessError as exc:
        if isinstance(exc.stderr, bytes):
            sys.stderr.buffer.write(exc.stderr)
        elif exc.stderr:
            sys.stderr.write(exc.stderr)
        raise SystemExit(exc.returncode) from exc
    if return_code != 0:
        raise SystemExit(return_code)
