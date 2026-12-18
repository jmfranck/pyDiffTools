import io
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

from lxml import html
import pytest
from pydifftools import command_line, continuous, outline
from pydifftools.continuous import run_pandoc, confirm_restore_comment_filter
from pydifftools.command_line import mfs
from pydifftools.command_registry import _COMMAND_SPECS
from pydifftools.forward_search import ForwardSearchUnavailable
from pydifftools.git_gd import (
    DiffEntry,
    IMAGE_DIFFTOOL_NAME,
    build_difftool_command,
    build_entries,
    build_image_difftool_command,
    build_image_score_command,
    is_raster_image_entry,
)


@pytest.fixture(autouse=True)
def isolated_forward_search_registry(monkeypatch):
    """Keep mocked listener tests independent of running desktop sessions."""
    monkeypatch.setattr(command_line, "directory_port", lambda *_a, **_k: None)


def _make_cli_env(tmp_path):
    repo_root = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    stub_dir = tmp_path / "stubs"
    stub_dir.mkdir()
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    env["HOME"] = str(home_dir)
    (stub_dir / "argcomplete.py").write_text(
        "def autocomplete(parser):\n    return None\n"
    )
    (stub_dir / "numpy.py").write_text(
        "def array(*args, **kwargs):\n    return []\n"
        "def cumsum(*args, **kwargs):\n    return []\n"
        "def argmin(*args, **kwargs):\n    return 0\n"
    )
    (stub_dir / "psutil.py").write_text("pass\n")
    bib_path = home_dir / "testlib.bib"
    bib_path.write_text("@book{dummy, title={Dummy}}\n")
    # Ensure CLI subprocesses can see conda-installed tools and libraries.
    env["PATH"] = f"/root/conda/bin:{env['PATH']}"
    if "PYTHONPATH" in env:
        env["PYTHONPATH"] = (
            f"{stub_dir}:{repo_root}:/root/conda/lib/python3.12/site-packages:"
            f"{env['PYTHONPATH']}"
        )
    else:
        env["PYTHONPATH"] = (
            f"{stub_dir}:{repo_root}:/root/conda/lib/python3.12/site-packages"
        )
    env["PYDIFFTOOLS_FAKE_MATHJAX"] = "1"
    env["PYDIFFTOOLS_UPDATE_CHECK_LAST_RAN_UTC_DATE"] = time.strftime(
        "%Y-%m-%d", time.gmtime()
    )
    return env


def write_minimal_bibliography_and_csl(target_dir):
    # Create citation support files that run_pandoc requires.
    (target_dir / "references.bib").write_text(
        "@misc{dummy_ref, author={Author Name}, title={Title}, year={2023}}"
    )
    (target_dir / "style.csl").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n<style'
        ' xmlns="http://purl.org/net/xbiblio/csl" version="1.0"'
        ' class="in-text">\n  <info>\n    <title>Minimal</title>\n   '
        " <id>minimal</id>\n    <updated>2023-01-01T00:00:00Z</updated>\n "
        " </info>\n  <citation>\n    <layout>\n      <text"
        ' variable="title"/>\n    </layout>\n  </citation>\n  <bibliography>\n'
        '    <layout>\n      <text variable="title"/>\n    </layout>\n '
        " </bibliography>\n</style>"
    )


def run_pandoc_with_stubbed_tools(
    tmp_path,
    monkeypatch,
    markdown_text="# Title\n\n<comment>hello</comment>\n",
    **kwargs,
):
    markdown_file = tmp_path / "notes.md"
    html_file = tmp_path / "notes.html"
    markdown_file.write_text(markdown_text)
    monkeypatch.setattr(
        "pydifftools.continuous.shutil.which", lambda _name: "/usr/bin/tool"
    )

    def fake_run(command):
        Path(command[command.index("-o") + 1]).write_text(
            "<html><head></head><body>ok</body></html>"
        )

    monkeypatch.setattr("pydifftools.continuous.subprocess.run", fake_run)
    run_pandoc(str(markdown_file), str(html_file), **kwargs)
    return html_file


def test_wgrph_missing_file(tmp_path):
    env = _make_cli_env(tmp_path)
    cmd = [
        sys.executable,
        "-m",
        "pydifftools.command_line",
        "wgrph",
        str(tmp_path / "missing.yaml"),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env)
    assert proc.returncode != 0
    assert "YAML file not found" in proc.stderr


def test_file_completers_are_extension_specific(monkeypatch):
    from pydifftools import command_line

    class FakeFilesCompleter:
        def __init__(self, allowednames):
            self.allowednames = allowednames

    monkeypatch.setattr(command_line, "FilesCompleter", FakeFilesCompleter)

    parser = command_line.build_parser()
    wgrph_action = next(
        action
        for action in parser._pydifft_subparsers["wgrph"]._actions
        if action.dest == "yaml"
    )
    cpb_action = next(
        action
        for action in parser._pydifft_subparsers["cpb"]._actions
        if action.dest == "filename"
    )

    assert wgrph_action.completer.allowednames == ["*.yaml", "*.yml"]
    assert cpb_action.completer.allowednames == ["*.md"]
    for command, dest in [("wr", "filename"), ("wmatch", "arguments")]:
        action = next(
            action
            for action in parser._pydifft_subparsers[command]._actions
            if action.dest == dest
        )
        assert action.completer.allowednames == ["*.md", "*.tex"]


def test_wgrph_has_full_plan_flag():
    from pydifftools import command_line

    parser = command_line.build_parser()
    p_action = next(
        action
        for action in parser._pydifft_subparsers["wgrph"]._actions
        if action.dest == "p"
    )

    assert "-p" in p_action.option_strings


def _collect_argcomplete_suggestions(monkeypatch, comp_line):
    argcomplete = pytest.importorskip("argcomplete")
    from argcomplete import io as argcomplete_io
    from pydifftools import command_line

    parser = command_line.build_parser()
    output = io.StringIO()
    monkeypatch.setattr(
        argcomplete.CompletionFinder, "_init_debug_stream", lambda self: None
    )
    monkeypatch.setattr(argcomplete_io, "debug_stream", io.StringIO())
    monkeypatch.setenv("_ARGCOMPLETE", "1")
    monkeypatch.setenv("_ARGCOMPLETE_IFS", "\013")
    monkeypatch.setenv("COMP_LINE", comp_line)
    monkeypatch.setenv("COMP_POINT", str(len(comp_line)))

    class CompletionExit(Exception):
        def __init__(self, code):
            self.code = code

    def exit_method(code=0):
        raise CompletionExit(code)

    with pytest.raises(CompletionExit) as excinfo:
        try:
            argcomplete.autocomplete(
                parser,
                always_complete_options=False,
                exit_method=exit_method,
                output_stream=output,
            )
        except TypeError as exc:
            if "unexpected keyword argument" not in str(exc):
                raise
            argcomplete.autocomplete(parser)
    assert excinfo.value.code == 0
    suggestions = [j.rstrip() for j in output.getvalue().split("\013") if j]
    assert argcomplete is not None
    return suggestions


def test_argcomplete_root_only_lists_subcommands(monkeypatch):
    suggestions = _collect_argcomplete_suggestions(monkeypatch, "pydifft ")

    assert sorted(suggestions) == sorted(_COMMAND_SPECS)
    assert all(not j.startswith("-") for j in suggestions)


def test_argcomplete_completes_subcommand_prefix(monkeypatch):
    suggestions = _collect_argcomplete_suggestions(monkeypatch, "pydifft wg")

    assert suggestions == ["wgrph"]


@pytest.mark.parametrize("line", [
    "pydifft --add_to_git ", "pydifft --add_to_git gd ",
])
def test_argcomplete_lists_git_installation_choices(monkeypatch, line):
    assert sorted(_collect_argcomplete_suggestions(monkeypatch, line)) == [
        "gd", "mergein", "pd", "reattach", "tree", "wmerge",
    ]


def test_argcomplete_wgrph_filters_to_yaml_files(monkeypatch, tmp_path):
    plans_dir = tmp_path / "plans"
    plans_dir.mkdir()
    (plans_dir / "phase1.txt").write_text("nope\n")
    (plans_dir / "phase2.yaml").write_text("nodes: {}\n")
    (plans_dir / "phase3.yml").write_text("nodes: {}\n")
    (plans_dir / "phone.md").write_text("# nope\n")
    monkeypatch.chdir(tmp_path)

    suggestions = _collect_argcomplete_suggestions(
        monkeypatch, "pydifft wgrph -d plans/ph"
    )

    assert suggestions == ["plans/phase2.yaml", "plans/phase3.yml"]


@pytest.mark.parametrize("command", ["wr", "wmatch", "wmatch first.md"])
@pytest.mark.parametrize("prefix", ["", "docs/", "docs/sample"])
def test_argcomplete_wr_and_wmatch_filter_files(
    monkeypatch, tmp_path, command, prefix
):
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    for directory in [tmp_path, docs_dir]:
        for extension in ["md", "tex", "txt", "yaml", "qmd"]:
            (directory / f"sample.{extension}").write_text("text\n")
        (directory / "sample_folder").mkdir()
    monkeypatch.chdir(tmp_path)

    suggestions = _collect_argcomplete_suggestions(
        monkeypatch, f"pydifft {command} {prefix}"
    )

    base = "docs/" if prefix.startswith("docs/") else ""
    expected = [base + name for name in [
        "sample.md", "sample.tex", "sample_folder/"
    ]]
    if not prefix:
        expected.append("docs/")
    assert sorted(suggestions) == sorted(expected)


def test_tex2qmd_cli(tmp_path):
    env = _make_cli_env(tmp_path)
    sample = (
        Path(__file__).resolve().parents[1] / "fixtures" / "tex" / "sample.tex"
    )
    target = tmp_path / "example.tex"
    target.write_text(sample.read_text())
    cmd = [
        sys.executable,
        "-m",
        "pydifftools.command_line",
        "tex2qmd",
        str(target),
    ]
    proc = subprocess.run(
        cmd, capture_output=True, text=True, env=env, cwd=tmp_path
    )
    # --- NEW DEBUGGING LINES ---
    if proc.returncode != 0:
        print("--- Subprocess STDOUT ---")
        print(proc.stdout)
        print("--- Subprocess STDERR ---")
        print(proc.stderr)
        print("-------------------------")
    # ---------------------------
    assert proc.returncode == 0
    assert target.with_suffix(".qmd").exists()


def test_qmdinit_and_qmdb(tmp_path):
    env = _make_cli_env(tmp_path)
    project_dir = tmp_path / "proj"
    cmd_init = [
        sys.executable,
        "-m",
        "pydifftools.command_line",
        "qmdinit",
        str(project_dir),
    ]
    proc_init = subprocess.run(
        cmd_init, capture_output=True, text=True, env=env
    )
    assert proc_init.returncode == 0
    mathjax = (
        project_dir / "_template" / "mathjax" / "es5" / "tex-mml-chtml.js"
    )
    assert mathjax.exists()
    cmd_build = [
        sys.executable,
        "-m",
        "pydifftools.command_line",
        "qmdb",
        "--no-browser",
    ]
    proc_build = subprocess.run(
        cmd_build,
        capture_output=True,
        text=True,
        env=env,
        cwd=project_dir,
    )
    assert proc_build.returncode == 0
    built = project_dir / "_build" / "project1" / "subproject1" / "tasks.html"
    assert built.exists()


def test_markdown_outline_reorder(tmp_path):
    env = _make_cli_env(tmp_path)
    sample = (
        Path(__file__).resolve().parents[1] / "fixtures" / "md" / "sample.md"
    )
    target = tmp_path / "sample.md"
    target.write_text(sample.read_text())
    cmd_extract = [
        sys.executable,
        "-m",
        "pydifftools.command_line",
        "xo",
        str(target),
    ]
    proc_extract = subprocess.run(
        cmd_extract, capture_output=True, text=True, env=env
    )
    assert proc_extract.returncode == 0
    outline_path = tmp_path / "sample_outline.md"
    assert outline_path.exists()
    outline_path.write_text(
        "*\tProject Notes\n"
        "\t*\tSecond Topic\n"
        "\t*\tDeep Dive\n"
        "\t\t\t\t*\tHidden Notes\n"
        "\t*\tFirst Topic\n"
    )
    cmd_reorder = [
        sys.executable,
        "-m",
        "pydifftools.command_line",
        "xore",
        str(target),
    ]
    proc_reorder = subprocess.run(
        cmd_reorder, capture_output=True, text=True, env=env
    )
    assert proc_reorder.returncode == 0
    content = target.read_text()
    assert content.index("## Second Topic") < content.index("## First Topic")
    assert "##### Hidden Notes" in content


def test_markdown_outline_roundtrip_preserves_text(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    original = (
        "---\n"
        "title: Example\n"
        "abstract: |\n"
        "    Some abstract.\n"
        "linkReferences: true\n"
        "---\n"
        "\n"
        "# Introduction\n"
        "\n"
        "### First point\n"
        "\n"
        "Text of the first point.\n"
        "\n"
        "```\n"
        "# not a heading\n"
        "```\n"
        "\n"
        "---\n"
        "\n"
        "### Second point\n"
        "Text right under the heading.\n"
        "\n"
        "# Conclusion\n"
        "\n"
        "Done.\n"
    )
    target = tmp_path / "paper.md"
    target.write_text(original)
    outline.xo("paper.md")
    outline_text = (tmp_path / "paper_outline.md").read_text()
    assert outline_text == (
        "*\tIntroduction\n"
        "\t\t*\tFirst point\n"
        "\t\t*\tSecond point\n"
        "*\tConclusion"
    )
    outline.xore("paper.md")
    assert target.read_text() == original


def test_tex_outline_uses_extension(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "paper.tex"
    target.write_text(
        "preamble\n\\section{Alpha}\nalpha text\n"
        "\\section{Beta}\nbeta text\n"
    )
    outline.xo("paper.tex")
    outline_path = tmp_path / "paper_outline.md"
    assert outline_path.read_text() == "*\tAlpha\n*\tBeta"
    outline_path.write_text("*\tBeta\n*\tAlpha\n")
    outline.xore("paper.tex")
    content = target.read_text()
    assert content.index("\\section{Beta}") < content.index(
        "\\section{Alpha}"
    )


def test_tex_outline_roundtrip_preserves_text(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    original = (
        "\\documentclass{article}\n"
        "\\begin{document}\n"
        "\\section{Introduction}\n"
        "Intro text with $x^2$.\n"
        "\n"
        "\\subsection{Rates of $k_{\\mathrm{HE}}$}\\label{sec:rates}\n"
        "Rate text.\n"
        "\\paragraph{A detail}\n"
        "Detail text.\n"
        "\\section{Conclusion}\n"
        "Done.\n"
        "\\end{document}\n"
    )
    target = tmp_path / "paper.tex"
    target.write_text(original)
    outline.xo("paper.tex")
    # the outline is a markdown list for tex sources too
    assert (tmp_path / "paper_outline.md").read_text() == (
        "*\tIntroduction\n"
        "\t*\tRates of $k_{\\mathrm{HE}}$\n"
        "\t\t\t*\tA detail\n"
        "*\tConclusion"
    )
    outline.xore("paper.tex")
    assert target.read_text() == original


def test_outline_indentation_sets_level(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "paper.tex").write_text(
        "\\section{Alpha}\na\n\\subsection{Beta}\nb\n"
    )
    (tmp_path / "paper.md").write_text("# Alpha\na\n\n## Beta\nb\n")
    for name in ["paper.tex", "paper.md"]:
        outline.xo(name)
        # promote Beta to the top level and demote Alpha under it
        (tmp_path / "paper_outline.md").write_text(
            "*\tBeta\n\t\t*\tAlpha\n"
        )
        outline.xore(name)
    assert (tmp_path / "paper.tex").read_text() == (
        "\\section{Beta}\nb\n\\subsubsection{Alpha}\na\n"
    )
    assert (tmp_path / "paper.md").read_text() == (
        "# Beta\nb\n### Alpha\na\n\n"
    )


def test_outline_refuses_to_drop_sections(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    original = "# Keep\nkeep text\n\n# Unwanted\nunwanted text\n"
    target = tmp_path / "paper.md"
    target.write_text(original)
    outline.xo("paper.md")
    outline_path = tmp_path / "paper_outline.md"
    outline_path.write_text("*\tKeep\n")
    with pytest.raises(ValueError, match="for deletion"):
        outline.xore("paper.md")
    # the failed reorder must leave the source untouched
    assert target.read_text() == original
    # a new heading lets the user collect sections to delete by hand
    outline_path.write_text("*\tKeep\n*\tfor deletion\n\t*\tUnwanted\n")
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    outline.xore("paper.md")
    assert target.read_text() == (
        "# Keep\nkeep text\n\n# for deletion\n## Unwanted\nunwanted text\n"
    )


def test_outline_rejects_duplicate_sections(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "paper.md").write_text("# Alpha\na\n")
    outline.xo("paper.md")
    (tmp_path / "paper_outline.md").write_text("*\tAlpha\n*\tAlpha\n")
    with pytest.raises(ValueError, match="more than once"):
        outline.xore("paper.md")


TSO4_OLD = "FIG: TSO4 isooctane T-cycle, w₀3 vs w₀20 [move earlier]"
TSO4_NEW = (
    "FIG: TSO4 isooctane T-cycle, w₀3 vs w₀20 [merge → T-cycle overview]"
)
CAT16_OLD = "FIG: CAT-16 T-cycle + shed-vs-w₀ series"
CAT16_NEW = "FIG: CAT-16 T-cycle + shed-vs-w₀ series (revised)"


def _write_rename_paper(tmp_path):
    target = tmp_path / "paper.md"
    target.write_text(
        "# Intro\nintro text\n\n"
        "# Methods\nmethods text\n\n"
        f"## {TSO4_OLD}\ntso4 text\n\n"
        f"## {CAT16_OLD}\ncat16 text\n\n"
        "# Conclusion\nconclusion text\n"
    )
    outline.xo("paper.md")
    return target


def test_outline_rename_detection(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = _write_rename_paper(tmp_path)
    (tmp_path / "paper_outline.md").write_text(
        "*\tIntro\n"
        "*\tConclusion\n"
        "*\tMaterials and Methods\n"
        "*\tOutlook\n"
        "*\tNEW: Side note\n"
        f"\t*\t{TSO4_NEW}\n"
        f"\t*\t{CAT16_NEW}\n"
        "*\tAppendix\n"
    )
    answers = ["1", "n", "1", "1"]
    prompts = []

    def fake_input(prompt):
        prompts.append(prompt)
        return answers.pop(0)

    monkeypatch.setattr("builtins.input", fake_input)
    outline.xore("paper.md")
    assert answers == []
    # the regression case: the true original must rank first, even though
    # the CAT-16 figure is also a rename candidate
    assert TSO4_NEW in prompts[2]
    assert f"1) [82] {TSO4_OLD}" in prompts[2]
    assert target.read_text() == (
        "# Intro\nintro text\n\n"
        "# Conclusion\nconclusion text\n"
        "# Materials and Methods\nmethods text\n\n"
        "# Outlook\n"
        "# NEW: Side note\n"
        f"## {TSO4_NEW}\ntso4 text\n\n"
        f"## {CAT16_NEW}\ncat16 text\n\n"
        "# Appendix\n"
    )


def test_outline_rename_abort(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = _write_rename_paper(tmp_path)
    original = target.read_text()
    (tmp_path / "paper_outline.md").write_text(
        "*\tIntro\n*\tMaterials and Methods\n"
        f"\t*\t{TSO4_OLD}\n\t*\t{CAT16_OLD}\n*\tConclusion\n"
    )
    monkeypatch.setattr("builtins.input", lambda prompt: "q")
    with pytest.raises(ValueError, match="aborted"):
        outline.xore("paper.md")
    assert target.read_text() == original


def test_outline_rejects_unknown_extension(tmp_path):
    target = tmp_path / "notes.txt"
    target.write_text("hello\n")
    with pytest.raises(ValueError):
        outline.xo(str(target))


def test_gd_install_sets_git_alias(monkeypatch, capsys):
    calls = []

    def fake_run(cmd, check=False, capture_output=False, text=False):
        calls.append(
            {
                "cmd": cmd,
                "check": check,
                "capture_output": capture_output,
                "text": text,
            }
        )
        if cmd[:5] == [
            "git",
            "config",
            "--global",
            "--get",
            "difftool.mygvim.cmd",
        ]:
            return subprocess.CompletedProcess(
                cmd, returncode=1, stdout="", stderr=""
            )
        return subprocess.CompletedProcess(
            cmd, returncode=0, stdout="", stderr=""
        )

    monkeypatch.setattr("pydifftools.git_gd.subprocess.run", fake_run)

    from pydifftools import command_line

    command_line.main(["--add_to_git", "gd"])
    assert calls[0]["cmd"] == [
        "git", "config", "--global", "--null", "--get", "alias.gd",
    ]
    assert calls[1]["cmd"] == [
        "git",
        "config",
        "--global",
        "alias.gd",
        '!f() { pydifft gd "$@"; }; f',
    ]
    assert calls[1]["check"] is True
    out = capsys.readouterr().out
    assert "alias.gd" in out
    assert "difftool.mygvim.cmd" in out


def test_gd_install_rejects_diff_args():
    from pydifftools import command_line

    with pytest.raises(SystemExit) as excinfo:
        command_line.main(["--add_to_git", "gd", "HEAD~1"])
    assert excinfo.value.code == 2


def test_gd_build_entries_sorts_by_change_count(monkeypatch):
    monkeypatch.setattr(
        "pydifftools.git_gd.changed_entries",
        lambda diff_args, pathspec: [
            DiffEntry(path="alpha.txt", added=0, deleted=0),
            DiffEntry(path="binary.bin", added=0, deleted=0),
            DiffEntry(path="beta.txt", added=0, deleted=0),
        ],
    )

    diff_args, entries = build_entries(["HEAD~1", "--", "docs"])
    assert diff_args == ["HEAD~1"]
    assert [entry.path for entry in entries] == [
        "alpha.txt",
        "beta.txt",
        "binary.bin",
    ]
    assert all(entry.added == -1 for entry in entries)
    assert all(entry.deleted == -1 for entry in entries)


def test_gd_sorts_adds_and_deletes_first_within_file_kind(monkeypatch):
    monkeypatch.setattr(
        "pydifftools.git_gd.changed_entries",
        lambda diff_args, pathspec: [
            DiffEntry(path="zeta.txt", added=0, deleted=0, status="M"),
            DiffEntry(path="bravo.txt", added=0, deleted=0, status="D"),
            DiffEntry(path="alpha.txt", added=0, deleted=0, status="A"),
            DiffEntry(path="zeta.png", added=0, deleted=0, status="M"),
            DiffEntry(path="delta.png", added=0, deleted=0, status="D"),
            DiffEntry(path="charlie.png", added=0, deleted=0, status="A"),
        ],
    )

    _diff_args, entries = build_entries(["HEAD"])

    assert [entry.path for entry in entries] == [
        "alpha.txt",
        "bravo.txt",
        "zeta.txt",
        "charlie.png",
        "delta.png",
        "zeta.png",
    ]


def test_gd_build_entries_tracks_renamed_file(tmp_path):
    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        subprocess.run(["git", "init", "-q"], check=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"], check=True
        )
        subprocess.run(["git", "config", "user.name", "Test User"], check=True)
        Path("old.txt").write_text("one\ntwo\nthree\n")
        subprocess.run(["git", "add", "old.txt"], check=True)
        subprocess.run(["git", "commit", "-q", "-m", "initial"], check=True)
        subprocess.run(["git", "mv", "old.txt", "new.txt"], check=True)
        Path("new.txt").write_text("one\nTWO\nthree\n")

        diff_args, entries = build_entries(["HEAD"])
    finally:
        os.chdir(cwd)

    assert diff_args == ["HEAD"]
    assert len(entries) == 1
    entry = entries[0]
    assert entry.status.startswith("R")
    assert entry.old_path == "old.txt"
    assert entry.new_path == "new.txt"
    assert entry.path == "new.txt"
    assert entry.added == -1
    assert entry.deleted == -1
    assert entry.diff_paths == ["old.txt", "new.txt"]
    assert entry.display_path == "old.txt\n  → new.txt"


def test_gd_pathspec_keeps_renamed_file_status(tmp_path):
    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        subprocess.run(["git", "init", "-q"], check=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"], check=True
        )
        subprocess.run(["git", "config", "user.name", "Test User"], check=True)
        Path("old.txt").write_text("one\ntwo\nthree\n")
        subprocess.run(["git", "add", "old.txt"], check=True)
        subprocess.run(["git", "commit", "-q", "-m", "initial"], check=True)
        subprocess.run(["git", "mv", "old.txt", "new.txt"], check=True)
        Path("new.txt").write_text("one\nTWO\nthree\n")

        _diff_args, entries_from_new_path = build_entries(
            ["HEAD", "--", "new.txt"]
        )
        _diff_args, entries_from_old_path = build_entries(
            ["HEAD", "--", "old.txt"]
        )
    finally:
        os.chdir(cwd)

    for entries in (entries_from_new_path, entries_from_old_path):
        assert len(entries) == 1
        entry = entries[0]
        assert entry.status.startswith("R")
        assert entry.old_path == "old.txt"
        assert entry.new_path == "new.txt"
        assert entry.diff_paths == ["old.txt", "new.txt"]


def test_gd_diff_entry_marks_exact_renames():
    entry = DiffEntry(
        path="new.txt",
        added=0,
        deleted=0,
        status="R100",
        old_path="old.txt",
        new_path="new.txt",
    )

    assert entry.is_exact_rename
    assert entry.diff_paths == ["old.txt", "new.txt"]
    assert entry.display_path == "old.txt → new.txt"


def test_gd_difftool_command_wraps_renames_for_merged_side():
    entry = DiffEntry(
        path="new.txt",
        added=1,
        deleted=1,
        status="R071",
        old_path="old.txt",
        new_path="new.txt",
    )

    cmd = build_difftool_command(
        ["HEAD"],
        entry,
        tool_cmd='~/gvim.sh -f -d -- "$LOCAL" "$MERGED"',
    )

    assert cmd[:3] == [
        "git",
        "-c",
        (
            'difftool.pydifft-gd-rename.cmd=MERGED="$REMOTE"; '
            '~/gvim.sh -f -d -- "$LOCAL" "$MERGED"'
        ),
    ]
    assert cmd[3:] == [
        "difftool",
        "--tool=pydifft-gd-rename",
        "--no-prompt",
        "--find-renames",
        "HEAD",
        "--",
        "old.txt",
        "new.txt",
    ]


def test_gd_opens_added_text_file_without_diff_mode():
    entry = DiffEntry(
        path="new file.txt", added=12, deleted=0, status="A"
    )

    cmd = build_difftool_command(
        ["HEAD"],
        entry,
        tool_cmd='/tmp/gvim.sh -f -d -- "$LOCAL" "$MERGED"',
    )

    assert cmd == ["/tmp/gvim.sh", "-f", "--", "new file.txt"]


def test_gd_routes_common_raster_extensions_to_image_viewer():
    for path in ("plot.png", "photo.JPG", "scan.tiff", "figure.webp"):
        assert is_raster_image_entry(
            DiffEntry(path=path, added=None, deleted=None)
        )

    assert not is_raster_image_entry(
        DiffEntry(path="notes.txt", added=1, deleted=1)
    )
    assert not is_raster_image_entry(
        DiffEntry(
            path="notes.txt",
            added=1,
            deleted=1,
            status="R050",
            old_path="plot.png",
            new_path="notes.txt",
        )
    )


def test_gd_builds_private_image_difftool_command():
    entry = DiffEntry(path="plot name.png", added=None, deleted=None)

    cmd = build_image_difftool_command(["--cached"], entry)

    assert cmd[:3] == [
        "git",
        "-c",
        cmd[2],
    ]
    assert cmd[2].startswith(f"difftool.{IMAGE_DIFFTOOL_NAME}.cmd=")
    assert "pydifftools.git_gd_image" in cmd[2]
    assert '"$LOCAL" "$REMOTE"' in cmd[2]
    assert cmd[3:] == [
        "difftool",
        f"--tool={IMAGE_DIFFTOOL_NAME}",
        "--no-prompt",
        "--find-renames",
        "--cached",
        "--",
        "plot name.png",
    ]


def test_tree_help_describes_history_pagination(capsys):
    from pydifftools.command_line import main

    main(["--help", "tree"])
    output = capsys.readouterr().out
    assert "commits around HEAD across all branches" in output
    assert "up and down arrows to load up to 40 newer or older" in output
    main(["--help", "gd"])
    output = capsys.readouterr().out
    assert "review unstaged changes, like git diff" in output
    assert "pydifft tree" in output


def test_tree_install_sets_git_alias(monkeypatch, capsys):
    from pydifftools import command_line
    from unittest.mock import Mock

    run = Mock()
    monkeypatch.setattr("pydifftools.git_gd.subprocess.run", run)
    command_line.main(["--add_to_git", "tree"])
    run.assert_called_once_with(
        ["git", "config", "--global", "alias.tree",
         '!f() { pydifft tree "$@"; }; f'],
        check=True,
    )
    assert "alias.tree -> !f() { pydifft tree" in capsys.readouterr().out


def test_gd_builds_background_image_score_command():
    entry = DiffEntry(path="plot name.png", added=None, deleted=None)

    cmd = build_image_score_command(["HEAD~"], entry)

    assert "pydifftools.git_gd_image" in cmd[2]
    assert "--score" in cmd[2]
    assert '"$LOCAL" "$REMOTE"' in cmd[2]
    assert cmd[3:] == [
        "difftool",
        f"--tool={IMAGE_DIFFTOOL_NAME}",
        "--no-prompt",
        "--find-renames",
        "HEAD~",
        "--",
        "plot name.png",
    ]


def test_cpb_hides_low_headers(tmp_path):
    env = _make_cli_env(tmp_path)

    # 1. Provide Markdown with a citation to avoid 'No citation element'
    # errors
    markdown_content = (
        "# Visible\n\n"
        "This text includes a reference [@dummy_ref].\n\n"
        "##### Hidden Header\nBody text.\n"
    )
    markdown_file = tmp_path / "notes.md"
    markdown_file.write_text(markdown_content)

    write_minimal_bibliography_and_csl(tmp_path)
    html_file = tmp_path / "notes.html"
    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        with patch.dict(os.environ, env, clear=False):
            run_pandoc(str(markdown_file), str(html_file))
    finally:
        os.chdir(cwd)
    html_content = html_file.read_text()
    assert "h5, h6 { display: none; }" in html_content
    assert "h4" not in html_content.split("display:")[-1]


def test_mfs_starts_cpb_when_socket_missing(tmp_path):
    (tmp_path / "notes.md").write_text("alpha\nneedle\nomega\n")
    (tmp_path / "other.md").write_text("does not match\n")

    calls = []

    def fake_send(address, search_text):
        calls.append((address, search_text))
        if len(calls) <= 2:
            raise ForwardSearchUnavailable("socket not ready")

    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        with patch("pydifftools.command_line.send_forward_search", fake_send):
            with patch("pydifftools.command_line.QMDB_PORT_ATTEMPTS", 1):
                with patch(
                    "pydifftools.command_line.os.fork", return_value=123
                ):
                    with patch("pydifftools.command_line.time.sleep"):
                        mfs(2, "notes.md")
        assert len(calls) == 3
        assert [json.loads(payload) for _, payload in calls] == [
            {"line": 2, "source": str(tmp_path / "notes.md")}
        ] * 3
    finally:
        os.chdir(cwd)


def test_mfs_waits_up_to_20_seconds_for_socket(tmp_path):
    (tmp_path / "notes.md").write_text("alpha\nneedle\nomega\n")

    calls = {"send": 0, "sleep": 0}

    def fake_send(_address, _search_text):
        calls["send"] += 1
        raise ForwardSearchUnavailable("socket not ready")

    def fake_sleep(_seconds):
        calls["sleep"] += 1

    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        with patch(
            "pydifftools.command_line.send_forward_search", fake_send
        ), patch("pydifftools.command_line.QMDB_PORT_ATTEMPTS", 1), patch(
            "pydifftools.command_line.os.fork", return_value=123
        ), patch(
            "pydifftools.command_line.time.sleep", fake_sleep
        ):
            try:
                mfs(2, "notes.md")
                assert False, "Expected mfs to raise RuntimeError"
            except RuntimeError as exc:
                assert "within 20 seconds" in str(exc)
        # We try cpb and one qmdb socket each time: one initial pass plus
        # 80 retry passes gives 162 connection attempts total.
        assert calls["send"] == 162
        assert calls["sleep"] == 80
    finally:
        os.chdir(cwd)


def test_mfs_uses_qmdb_socket_when_cpb_socket_missing(tmp_path):
    calls = {"send": [], "fork": 0}

    def fake_send(address, search_text):
        calls["send"].append((address, search_text))
        if len(calls["send"]) == 1:
            raise ForwardSearchUnavailable("cpb socket missing")

    def fake_fork():
        calls["fork"] += 1
        return 123

    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        with patch("pydifftools.command_line.send_forward_search", fake_send):
            with patch("pydifftools.command_line.os.fork", fake_fork):
                mfs(2, "notes.md")
        assert calls["fork"] == 0
        # Every qmdb session on the consecutive ports hears the search.
        attempts = command_line.QMDB_PORT_ATTEMPTS
        assert len(calls["send"]) == 1 + attempts
        assert [address[1] for address, _ in calls["send"][1:]] == [
            command_line.QMDB_FORWARD_SEARCH_PORT + offset
            for offset in range(attempts)
        ]
        assert all(
            json.loads(payload) == {
                "line": 2, "source": str(tmp_path / "notes.md")
            } for _, payload in calls["send"]
        )
    finally:
        os.chdir(cwd)


def test_run_pandoc_adds_css_lua_and_js_files_from_markdown_directory(
    tmp_path, monkeypatch
):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    markdown_file = project_dir / "notes.md"
    markdown_file.write_text("# Title\n")
    (project_dir / "references.bib").write_text(
        "@misc{dummy_ref, author={Author Name}, title={Title}, year={2023}}"
    )
    (project_dir / "style.csl").write_text(
        '<?xml version="1.0" encoding="utf-8"?><style '
        'xmlns="http://purl.org/net/xbiblio/csl" version="1.0"></style>'
    )
    (project_dir / "site.css").write_text("body { color: red; }\n")
    (project_dir / "print.css").write_text(
        "@media print { body { color: black; } }\n"
    )
    (project_dir / "cleanup.lua").write_text("return {}\n")
    (project_dir / "numbers.lua").write_text("return {}\n")
    (project_dir / "extras.js").write_text('console.log("extras");\n')
    (project_dir / "widgets.js").write_text('console.log("widgets");\n')
    html_file = tmp_path / "notes.html"
    captured_command = {}

    # Skip external tool checks and capture the exact pandoc command.
    monkeypatch.setattr(
        "pydifftools.continuous.shutil.which", lambda _name: "/usr/bin/tool"
    )

    def fake_run(command):
        captured_command["value"] = command
        with open(command[command.index("-o") + 1], "w",
                  encoding="utf-8") as fp:
            fp.write(
                '<html><head><script id="MathJax-script" '
                'src="MathJax-3.1.2/es5/tex-mml-chtml.js"></script></head>'
                "<body>ok</body></html>"
            )

    monkeypatch.setattr("pydifftools.continuous.subprocess.run", fake_run)

    run_pandoc(str(markdown_file), str(html_file))

    css_pairs = []
    lua_pairs = []
    command = captured_command["value"]
    for index, token in enumerate(command[:-1]):
        if token == "--css":
            css_pairs.append(command[index + 1])
        if token == "--lua-filter":
            lua_pairs.append(command[index + 1])
    assert css_pairs == [
        str(project_dir / "print.css"),
        str(project_dir / "site.css"),
    ]
    assert lua_pairs == [
        str(project_dir / "cleanup.lua"),
        str(project_dir / "numbers.lua"),
    ]
    html_content = html_file.read_text()
    assert "MathJax-script" in html_content
    assert (
        '<script src="' + str(project_dir / "extras.js") + '"></script>'
    ) in html_content
    assert (
        '<script src="' + str(project_dir / "widgets.js") + '"></script>'
    ) in html_content


def test_run_pandoc_allows_missing_bibliography_and_csl(
    tmp_path, monkeypatch
):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    markdown_file = project_dir / "notes.md"
    markdown_file.write_text("# Title\n")
    html_file = tmp_path / "notes.html"
    captured_command = {}

    monkeypatch.setattr(
        "pydifftools.continuous.shutil.which", lambda _name: "/usr/bin/tool"
    )

    def fake_run(command):
        captured_command["value"] = command
        with open(command[command.index("-o") + 1], "w",
                  encoding="utf-8") as fp:
            fp.write("<html><head></head><body>ok</body></html>")

    monkeypatch.setattr("pydifftools.continuous.subprocess.run", fake_run)

    run_pandoc(str(markdown_file), str(html_file))

    command = captured_command["value"]
    assert "--bibliography" not in command
    assert not any(token.startswith("--csl=") for token in command)


def test_run_pandoc_recovers_only_citeproc_keys_and_rebuilds_once(
    tmp_path, monkeypatch
):
    source = tmp_path / "content.md"
    source.write_text("[@missing]\n")
    bib = tmp_path / "library.bib"
    bib.write_text("% existing bibliography\n")
    html = tmp_path / "content.html"
    commands = []
    recoveries = []

    def fake_run(command):
        commands.append(command[:])
        Path(command[command.index("-o") + 1]).write_text(
            "<html><head></head><body>ok</body></html>"
        )
        diagnostic = Path(command[command.index("--log") + 1])
        diagnostic.write_text(
            json.dumps(
                [
                    {
                        "type": "CiteprocWarning",
                        "message": "citation missing not found",
                    },
                    {
                        "type": "CiteprocWarning",
                        "message": "citation missing not found",
                    },
                    {
                        "type": "OtherWarning",
                        "message": "citation unrelated not found",
                    },
                ]
            )
        )
        return subprocess.CompletedProcess(command, 0)

    def recover(path, keys, **kwargs):
        recoveries.append((path, keys, kwargs["source"]))
        return keys

    monkeypatch.setattr(continuous.subprocess, "run", fake_run)
    monkeypatch.setattr(continuous, "recover_bibliography", recover)
    monkeypatch.setattr(continuous.shutil, "which", lambda _name: "tool")
    run_pandoc(str(source), str(html))
    assert len(commands) == 2
    assert commands[0] == commands[1]
    assert recoveries == [(str(bib), ["missing"], str(source))]


def test_run_pandoc_does_not_recover_after_render_failure(
    tmp_path, monkeypatch
):
    source = tmp_path / "content.md"
    source.write_text("[@missing]\n")
    recoveries = []
    monkeypatch.setattr(
        continuous,
        "recover_bibliography",
        lambda *_a, **_k: recoveries.append(True),
    )
    monkeypatch.setattr(
        continuous.subprocess,
        "run",
        lambda command: subprocess.CompletedProcess(command, 1),
    )
    monkeypatch.setattr(continuous.shutil, "which", lambda _name: "tool")
    with pytest.raises(RuntimeError, match="Pandoc failed"):
        run_pandoc(str(source), str(tmp_path / "content.html"))
    assert recoveries == []


@pytest.mark.parametrize("status,expected", [(0, True), (1, False)])
def test_comment_dialog_returns_user_selection(monkeypatch, status, expected):
    # Both cpb dialogs use an isolated Qt process; preserve the existing
    # comment-filter dialog's interpretation of its subprocess result.
    monkeypatch.setattr(
        continuous.subprocess, "run",
        lambda *_a, **_k: subprocess.CompletedProcess([], status, "", ""),
    )
    assert confirm_restore_comment_filter("custom") is expected


def test_run_pandoc_orders_scholarly_metadata_before_author_blocks(
    tmp_path, monkeypatch
):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    markdown_file = project_dir / "notes.md"
    markdown_file.write_text("# Title\n")
    (project_dir / "references.bib").write_text(
        "@misc{dummy_ref, author={Author Name}, title={Title}, year={2023}}"
    )
    (project_dir / "style.csl").write_text(
        '<?xml version="1.0" encoding="utf-8"?><style '
        'xmlns="http://purl.org/net/xbiblio/csl" version="1.0"></style>'
    )
    (project_dir / "author-info-blocks.lua").write_text("return {}\n")
    (project_dir / "scholarly-metadata.lua").write_text("return {}\n")
    html_file = tmp_path / "notes.html"
    captured_command = {}

    monkeypatch.setattr(
        "pydifftools.continuous.shutil.which", lambda _name: "/usr/bin/tool"
    )

    def fake_run(command):
        captured_command["value"] = command
        with open(command[command.index("-o") + 1], "w",
                  encoding="utf-8") as fp:
            fp.write("<html><head></head><body>ok</body></html>")

    monkeypatch.setattr("pydifftools.continuous.subprocess.run", fake_run)

    run_pandoc(str(markdown_file), str(html_file))

    lua_pairs = []
    command = captured_command["value"]
    for index, token in enumerate(command[:-1]):
        if token == "--lua-filter":
            lua_pairs.append(command[index + 1])
    assert lua_pairs == [
        str(project_dir / "scholarly-metadata.lua"),
        str(project_dir / "author-info-blocks.lua"),
    ]


def test_run_pandoc_raises_when_pandoc_does_not_create_html(
    tmp_path, monkeypatch
):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    markdown_file = project_dir / "notes.md"
    markdown_file.write_text("# Title\n")
    (project_dir / "references.bib").write_text(
        "@misc{dummy_ref, author={Author Name}, title={Title}, year={2023}}"
    )
    (project_dir / "style.csl").write_text(
        '<?xml version="1.0" encoding="utf-8"?><style '
        'xmlns="http://purl.org/net/xbiblio/csl" version="1.0"></style>'
    )
    html_file = tmp_path / "notes.html"

    monkeypatch.setattr(
        "pydifftools.continuous.shutil.which", lambda _name: "/usr/bin/tool"
    )
    monkeypatch.setattr(
        "pydifftools.continuous.subprocess.run",
        lambda _command: subprocess.CompletedProcess(_command, 0),
    )

    with pytest.raises(RuntimeError, match="did not create"):
        run_pandoc(str(markdown_file), str(html_file))


def test_run_pandoc_raises_when_pandoc_fails(tmp_path, monkeypatch):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    markdown_file = project_dir / "notes.md"
    markdown_file.write_text("# Title\n")
    (project_dir / "references.bib").write_text(
        "@misc{dummy_ref, author={Author Name}, title={Title}, year={2023}}"
    )
    (project_dir / "style.csl").write_text(
        '<?xml version="1.0" encoding="utf-8"?><style '
        'xmlns="http://purl.org/net/xbiblio/csl" version="1.0"></style>'
    )
    html_file = tmp_path / "notes.html"

    monkeypatch.setattr(
        "pydifftools.continuous.shutil.which", lambda _name: "/usr/bin/tool"
    )
    monkeypatch.setattr(
        "pydifftools.continuous.subprocess.run",
        lambda _command: subprocess.CompletedProcess(_command, 1),
    )

    with pytest.raises(RuntimeError, match="Pandoc failed"):
        run_pandoc(str(markdown_file), str(html_file))


def test_run_pandoc_copies_comment_assets_when_comment_tags_present(
    tmp_path, monkeypatch
):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    markdown_file = project_dir / "notes.md"
    markdown_file.write_text("# Title\n\n<comment>hello</comment>\n")
    (project_dir / "references.bib").write_text(
        "@misc{dummy_ref, author={Author Name}, title={Title}, year={2023}}"
    )
    (project_dir / "style.csl").write_text(
        '<?xml version="1.0" encoding="utf-8"?><style '
        'xmlns="http://purl.org/net/xbiblio/csl" version="1.0"></style>'
    )
    html_file = tmp_path / "notes.html"

    monkeypatch.setattr(
        "pydifftools.continuous.shutil.which", lambda _name: "/usr/bin/tool"
    )

    def fake_run(command):
        with open(command[command.index("-o") + 1], "w",
                  encoding="utf-8") as fp:
            fp.write("<html><head></head><body>ok</body></html>")

    monkeypatch.setattr("pydifftools.continuous.subprocess.run", fake_run)

    run_pandoc(str(markdown_file), str(html_file))

    assert (project_dir / "comments.css").exists()
    assert (project_dir / "comments_author_colors.css").exists()
    assert (project_dir / "comment_tags.lua").exists()
    assert (project_dir / "comment_toggle.js").exists()


def test_run_pandoc_copies_comment_assets_for_comment_div_blocks(
    tmp_path, monkeypatch
):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    markdown_file = project_dir / "notes.md"
    markdown_file.write_text("::: {.comment-right}\nhello\n:::\n")
    html_file = tmp_path / "notes.html"

    monkeypatch.setattr(
        "pydifftools.continuous.shutil.which", lambda _name: "/usr/bin/tool"
    )

    def fake_run(command):
        with open(command[command.index("-o") + 1], "w",
                  encoding="utf-8") as fp:
            fp.write("<html><head></head><body>ok</body></html>")

    monkeypatch.setattr("pydifftools.continuous.subprocess.run", fake_run)

    run_pandoc(str(markdown_file), str(html_file))

    assert (project_dir / "comments.css").exists()
    assert (project_dir / "comments_author_colors.css").exists()
    assert (project_dir / "comment_tags.lua").exists()
    assert (project_dir / "comment_toggle.js").exists()


def test_run_pandoc_renders_author_tags_and_divs_with_header_color(tmp_path):
    markdown_file = tmp_path / "notes.md"
    html_file = tmp_path / "notes.html"
    markdown_file.write_text(
        "---\nJFcolor: '#d455aa'\n---\n\n"
        "Before <JFcom>inline</JFcom> after.\n\n"
        "::: {.JFcom-left}\nblock comment\n:::\n"
    )
    write_minimal_bibliography_and_csl(tmp_path)

    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        run_pandoc(str(markdown_file), str(html_file))
    finally:
        os.chdir(cwd)

    html_content = html_file.read_text()
    assert 'data-comment-author="JF"' in html_content
    assert "--comment-accent-color: #d455aa" in html_content
    assert "--comment-accent-background-color: #f9e9f4" in html_content
    assert 'class="comment-left"' in html_content
    assert "comments_author_colors.css" in html_content


@pytest.mark.parametrize("list_tag", ["none", "ul", "ol"])
@pytest.mark.parametrize("paragraph_count", [1, 2])
@pytest.mark.parametrize(
    "before", ["\n", "\n\n"], ids=["before-tight", "before-blank"]
)
@pytest.mark.parametrize(
    "start", ["\n", "\n\n"], ids=["start-tight", "start-blank"]
)
@pytest.mark.parametrize("end", ["\n", "\n\n"], ids=["end-tight", "end-blank"])
@pytest.mark.parametrize(
    "after", [" ", "\n", "\n\n"],
    ids=["after-same-line", "after-tight", "after-blank"],
)
def test_run_pandoc_keeps_jfcom_content_in_the_bubble(
    tmp_path, monkeypatch, list_tag, paragraph_count, before, start, end, after
):
    paragraphs = ["First comment paragraph.", "Second comment paragraph."][
        :paragraph_count
    ]
    items = ["First comment item.", "Second comment item."]
    comment = "\n\n".join(paragraphs)
    if list_tag != "none":
        markers = ["3.", "4."] if list_tag == "ol" else ["-", "-"]
        comment += "\n\n" + "\n".join(
            f"{marker} {item}" for marker, item in zip(markers, items)
        )
    source = tmp_path / "notes.md"
    output = tmp_path / "notes.html"
    source.write_text(
        "---\nJFcolor: '#d455aa'\n---\n\n"
        f"Manuscript before.{before}<JFcom>{start}{comment}{end}</JFcom>"
        f"{after}Manuscript after.\n"
    )
    monkeypatch.chdir(tmp_path)
    run_pandoc(str(source), str(output))

    body = html.parse(str(output)).find("body")
    bubbles = body.xpath('.//*[@data-comment-author="JF"]')
    assert len(bubbles) == 1
    bubble = bubbles[0]
    expected = paragraphs + (items if list_tag != "none" else [])
    assert " ".join(bubble.text_content().split()) == " ".join(expected)
    assert bubble.xpath(".//p/text()") == (
        paragraphs if bubble.tag == "div" else []
    )
    assert [node.tag for node in bubble.xpath(".//ol | .//ul")] == (
        [list_tag] if list_tag != "none" else []
    )
    if list_tag != "none":
        assert [node.text_content() for node in bubble.xpath(".//li")] == items
    if list_tag == "ol":
        assert bubble.find("ol").get("start") == "3"

    bubble.drop_tree()
    assert " ".join(body.text_content().split()) == (
        "Manuscript before. Manuscript after."
    )
    assert [
        " ".join(p.text_content().split())
        for p in body.xpath(".//p[normalize-space()]")
    ] == (
        ["Manuscript before. Manuscript after."]
        if before == "\n" and after != "\n\n"
        else ["Manuscript before.", "Manuscript after."]
    )


@pytest.mark.parametrize("mode", ["default", "margin", "none"])
def test_run_pandoc_rescans_after_jfcom_list(tmp_path, monkeypatch, mode):
    source = tmp_path / "notes.md"
    output = tmp_path / "notes.html"
    source.write_text(
        "---\nJFcolor: '#d455aa'\n---\n\n"
        "<JFcom>\n  First note.\n\n  - List item.\n</JFcom>\n"
        "Manuscript before.\n<JFcom>\n  Second note.\n\n"
        "  Second paragraph.\n</JFcom>\n"
        "<JFcom>\n  Third note.\n\n  Third paragraph.\n</JFcom>\n"
        "Manuscript after.\n"
    )
    monkeypatch.chdir(tmp_path)
    run_pandoc(
        str(source), str(output), comments_to_margin=mode == "margin",
        no_comments=mode == "none",
    )

    body = html.parse(str(output)).find("body")
    bubbles = body.xpath('.//*[@data-comment-author="JF"]')
    assert [" ".join(node.text_content().split()) for node in bubbles] == (
        [] if mode == "none" else [
            "First note. List item.",
            "Second note. Second paragraph.",
            "Third note. Third paragraph.",
        ]
    )
    for bubble in bubbles:
        bubble.drop_tree()
    assert [
        " ".join(p.text_content().split()) for p in body.xpath(".//p")
    ] == [
        "Manuscript before. Manuscript after.",
    ]
    assert not body.xpath(".//jfcom")


def test_no_comments_filter_removes_author_tags_and_blocks(tmp_path):
    markdown_file = tmp_path / "notes.md"
    html_file = tmp_path / "notes.html"
    markdown_file.write_text(
        "---\nJFcolor: '#d455aa'\n---\n\n"
        "Before <JFcom>private note</JFcom> after.\n\n"
        "::: {.JFcom-right}\nprivate block\n:::\n"
    )
    write_minimal_bibliography_and_csl(tmp_path)

    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        run_pandoc(str(markdown_file), str(html_file), no_comments=True)
    finally:
        os.chdir(cwd)

    html_content = html_file.read_text()
    assert "private note" not in html_content
    assert "private block" not in html_content
    assert "comment-pin" not in html_content


def test_run_pandoc_does_not_overwrite_existing_comment_assets(
    tmp_path, monkeypatch
):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    markdown_file = project_dir / "notes.md"
    markdown_file.write_text("# Title\n\n<comment>hello</comment>\n")
    (project_dir / "references.bib").write_text(
        "@misc{dummy_ref, author={Author Name}, title={Title}, year={2023}}"
    )
    (project_dir / "style.csl").write_text(
        '<?xml version="1.0" encoding="utf-8"?><style '
        'xmlns="http://purl.org/net/xbiblio/csl" version="1.0"></style>'
    )
    for asset_name in [
        "comments.css",
        "comment_tags.lua",
        "comment_toggle.js",
    ]:
        (project_dir / asset_name).write_text(f"local override {asset_name}\n")
    html_file = tmp_path / "notes.html"

    monkeypatch.setattr(
        "pydifftools.continuous.shutil.which", lambda _name: "/usr/bin/tool"
    )
    prompt_calls = []

    def keep_custom_filter(active_mode):
        prompt_calls.append(active_mode)
        return False

    monkeypatch.setattr(
        continuous, "confirm_restore_comment_filter", keep_custom_filter
    )

    def fake_run(command):
        with open(command[command.index("-o") + 1], "w",
                  encoding="utf-8") as fp:
            fp.write("<html><head></head><body>ok</body></html>")

    monkeypatch.setattr("pydifftools.continuous.subprocess.run", fake_run)

    run_pandoc(str(markdown_file), str(html_file))

    for asset_name in [
        "comments.css",
        "comment_tags.lua",
        "comment_toggle.js",
    ]:
        assert (project_dir / asset_name).read_text() == (
            f"local override {asset_name}\n"
        )
    assert prompt_calls == ["custom"]


def test_append_autorefresh_persists_comment_hidden_state(tmp_path):
    html_file = tmp_path / "notes.html"
    html_file.write_text("<html><head></head><body>ok</body></html>")

    continuous.append_autorefresh(str(html_file))

    html_content = html_file.read_text()
    assert "commentHiddenBubbleIndexes" in html_content
    assert "commentBubbleSelector" in html_content
    assert "classList.contains('comment-hidden')" in html_content
    assert "classList.add('comment-hidden')" in html_content


def test_comment_filter_mode_classifies_packaged_filters_and_custom(tmp_path):
    package_dir = Path(continuous.__file__).resolve().parent
    active_filter = tmp_path / "comment_tags.lua"

    active_filter.write_text((package_dir / "comment_tags.lua").read_text())
    assert continuous._comment_filter_mode(active_filter) == "default"

    active_filter.write_text(
        (package_dir / "comment_tags_no_comments.lua").read_text()
    )
    assert continuous._comment_filter_mode(active_filter) == "none"

    active_filter.write_text(
        (package_dir / "comment_tags_no_comments.lua").read_text()
        + "\n-- local edit\n"
    )
    assert continuous._comment_filter_mode(active_filter) == "custom"

    active_filter.unlink()
    assert continuous._comment_filter_mode(active_filter) == "missing"


def test_default_comment_filter_does_not_prompt(tmp_path, monkeypatch):
    package_dir = Path(continuous.__file__).resolve().parent
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    active_filter = project_dir / "comment_tags.lua"
    active_filter.write_text((package_dir / "comment_tags.lua").read_text())

    def fail_prompt(_active_mode):
        raise AssertionError("default filter should not prompt")

    monkeypatch.setattr(
        continuous, "confirm_restore_comment_filter", fail_prompt
    )

    run_pandoc_with_stubbed_tools(project_dir, monkeypatch)

    assert active_filter.read_text() == (
        package_dir / "comment_tags.lua"
    ).read_text()


def test_comment_filter_mode_switches_to_margin_and_back(
    tmp_path, monkeypatch
):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    active_filter = project_dir / "comment_tags.lua"
    inactive_filter = project_dir / "comment_tags.lua.inactive"
    package_dir = Path(continuous.__file__).resolve().parent
    normal_filter = (package_dir / "comment_tags.lua").read_text()
    active_filter.write_text(normal_filter)

    run_pandoc_with_stubbed_tools(
        project_dir, monkeypatch, comments_to_margin=True
    )
    active_margin = active_filter.read_text()
    assert continuous.MARGIN_COMMENTS_FILTER_MARKER in active_margin
    assert not inactive_filter.exists()

    run_pandoc_with_stubbed_tools(project_dir, monkeypatch)
    assert active_filter.read_text() == normal_filter
    assert not inactive_filter.exists()


def test_no_comments_filter_restore_prompt_can_restore_default(
    tmp_path, monkeypatch
):
    package_dir = Path(continuous.__file__).resolve().parent
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    active_filter = project_dir / "comment_tags.lua"
    active_filter.write_text(
        (package_dir / "comment_tags_no_comments.lua").read_text()
    )
    css_file = project_dir / "comments.css"
    css_file.write_text("old local stylesheet\n")
    prompt_calls = []

    def restore_default(active_mode):
        prompt_calls.append(active_mode)
        return True

    monkeypatch.setattr(
        continuous, "confirm_restore_comment_filter", restore_default
    )

    run_pandoc_with_stubbed_tools(project_dir, monkeypatch)

    assert prompt_calls == ["none"]
    assert active_filter.read_text() == (
        package_dir / "comment_tags.lua"
    ).read_text()
    assert css_file.read_text() == (package_dir / "comments.css").read_text()


def test_no_comments_filter_restore_prompt_can_keep_filter(
    tmp_path, monkeypatch
):
    package_dir = Path(continuous.__file__).resolve().parent
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    active_filter = project_dir / "comment_tags.lua"
    no_comments_text = (
        package_dir / "comment_tags_no_comments.lua"
    ).read_text()
    active_filter.write_text(no_comments_text)
    css_file = project_dir / "comments.css"
    css_file.write_text("keep local stylesheet\n")

    monkeypatch.setattr(
        continuous, "confirm_restore_comment_filter", lambda _mode: False
    )

    run_pandoc_with_stubbed_tools(project_dir, monkeypatch)

    assert active_filter.read_text() == no_comments_text
    assert css_file.read_text() == "keep local stylesheet\n"


def test_no_comments_filter_prompt_only_appears_once_per_session(
    tmp_path, monkeypatch
):
    package_dir = Path(continuous.__file__).resolve().parent
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    active_filter = project_dir / "comment_tags.lua"
    active_filter.write_text(
        (package_dir / "comment_tags_no_comments.lua").read_text()
    )
    prompt_calls = []

    def keep_comments_hidden(active_mode):
        prompt_calls.append(active_mode)
        return False

    monkeypatch.setattr(
        continuous,
        "confirm_restore_comment_filter",
        keep_comments_hidden,
    )
    comment_filter_session = {}

    run_pandoc_with_stubbed_tools(
        project_dir,
        monkeypatch,
        comment_filter_session=comment_filter_session,
    )
    run_pandoc_with_stubbed_tools(
        project_dir,
        monkeypatch,
        comment_filter_session=comment_filter_session,
    )

    assert prompt_calls == ["none"]
    assert comment_filter_session == {
        "show_comments": False,
        "no_comments_sha256": continuous._comment_filter_digest(active_filter),
    }


def test_comment_filter_prompt_uses_clear_button_labels(monkeypatch):
    def fake_run(command, **_kwargs):
        prompt_script = command[2]
        assert "sys.argv[3]" in prompt_script
        assert "sys.argv[4]" in prompt_script
        assert command[5:7] == [
            "keep no comments",
            "update filter and styles; show comments",
        ]
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(continuous.subprocess, "run", fake_run)

    assert continuous.confirm_restore_comment_filter("none") is False


def test_custom_filter_restore_prompt_can_keep_filter(tmp_path, monkeypatch):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    active_filter = project_dir / "comment_tags.lua"
    active_filter.write_text("local custom filter\n")

    monkeypatch.setattr(
        continuous, "confirm_restore_comment_filter", lambda _mode: False
    )

    run_pandoc_with_stubbed_tools(project_dir, monkeypatch)

    assert active_filter.read_text() == "local custom filter\n"


def test_custom_filter_restore_prompt_can_restore_default(
    tmp_path, monkeypatch
):
    package_dir = Path(continuous.__file__).resolve().parent
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    active_filter = project_dir / "comment_tags.lua"
    active_filter.write_text("local custom filter\n")
    prompt_calls = []

    def restore_default(active_mode):
        prompt_calls.append(active_mode)
        return True

    monkeypatch.setattr(
        continuous, "confirm_restore_comment_filter", restore_default
    )

    run_pandoc_with_stubbed_tools(project_dir, monkeypatch)

    assert prompt_calls == ["custom"]
    assert active_filter.read_text() == (
        package_dir / "comment_tags.lua"
    ).read_text()


def test_comment_filter_mode_restores_repo_default_when_inactive_missing(
    tmp_path, monkeypatch
):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    active_filter = project_dir / "comment_tags.lua"
    inactive_filter = project_dir / "comment_tags.lua.inactive"

    margin_repo_filter = (
        Path(continuous.__file__).resolve().parent / "comment_tags_margin.lua"
    )
    active_filter.write_text(margin_repo_filter.read_text())

    run_pandoc_with_stubbed_tools(project_dir, monkeypatch)

    assert active_filter.exists()
    assert not inactive_filter.exists()
    assert (
        continuous.MARGIN_COMMENTS_FILTER_MARKER
        not in active_filter.read_text()
    )


def test_margin_comment_filter_uses_overlay_style_for_inline_comments():
    margin_filter = (
        Path(continuous.__file__).resolve().parent / "comment_tags_margin.lua"
    ).read_text()
    assert "comment-inline-margin" in margin_filter
    assert "comment-margin-left" in margin_filter
    assert "comment-inline-break-before" in margin_filter
    assert "comment-inline-break-after" in margin_filter
    assert "comment-pin comment-pin-block" in margin_filter
    assert "pandoc.RawInline(" in margin_filter


def test_no_comments_filter_ships_with_special_marker():
    no_comments_filter = (
        Path(continuous.__file__).resolve().parent
        / "comment_tags_no_comments.lua"
    ).read_text()
    assert continuous.NO_COMMENTS_FILTER_MARKER in no_comments_filter
    assert "function Div(el)" in no_comments_filter
    assert "function Inlines(inlines)" in no_comments_filter
    assert "function Blocks(blocks)" in no_comments_filter


def test_run_pandoc_comment_tag_regression_end_to_end(tmp_path, monkeypatch):
    # This markdown reproduces the current failing mode where list content
    # inside <comment> leaks into the main body text.
    markdown_content = """Because these contributions have a smaller
linewidth and because the amplitude of the
derivative signal is inversely proportional
to the square of the linewidth,
the spectrum responds correspondingly dramatically
to contributions from the RMs with low local
concentration.
<comment>
☐ TODO:
    Include a comparison of actual lines in the
    plot.
</comment>
<comment>
☐ TODO:
    Make sure the git repo has the updated
    version of the plot that you crafted and
    presented on slack!!
</comment>
Correspondingly,
<comment>
☐ TODO:
Here, you want to guide people more
explicitly through exactly what you are
talking about:

* For people unaccustomed to ESR spectra, you
    want to specifically talk in terms of the
    "initial positive maximum" and the "final
    minimum".
* You need to be sure that you're
    explaining that in this concentration
    range, you transition from three resolved
    hyperfine lines to a single, broad line.
</comment>
ESR measurements at lower water loading include [@dummy_ref].

<comment>
☐ TODO:
    I think a lot of the following caption is
    description.
</comment>

::: {.comment-right}
☐ TODO:
It's still unclear what causes the low-$E_a$ region.
:::
"""
    markdown_file = tmp_path / "notes.md"
    html_file = tmp_path / "notes.html"
    markdown_file.write_text(markdown_content)
    write_minimal_bibliography_and_csl(tmp_path)
    monkeypatch.setattr(
        "pydifftools.wrap_sentences.markdown_lint_issues_from_text",
        lambda *_args, **_kwargs: [],
    )

    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        run_pandoc(str(markdown_file), str(html_file))
    finally:
        os.chdir(cwd)

    html_content = html_file.read_text()

    # Ensure comments generated from <comment> tags and .comment-right blocks
    # are rendered as bubbles in the output html.
    assert html_content.count('class="comment-pin"') >= 3
    assert 'class="comment-right"' in html_content

    # Regression assertion: this phrase should be present inside a comment
    # overlay and not leaked into a main-body list.
    phrase = "For people unaccustomed to ESR spectra"
    assert phrase in html_content
    assert '<div class="comment-overlay comment-right"' in html_content
    assert "<ul>" in html_content

    # Confirm the bullet list is inside a comment overlay block.
    overlay_with_list = False
    sections = html_content.split('<div class="comment-overlay comment-right"')
    for section in sections[1:]:
        if phrase in section and "<ul>" in section:
            overlay_with_list = True
            break
    assert overlay_with_list


def test_run_pandoc_no_comments_removes_all_comment_rendering(
    tmp_path, monkeypatch
):
    markdown_content = """Lead-in prose that should remain.
<comment>
Inline comment text that should disappear.
</comment>
Middle sentence.

<comment-right>
Block comment text that should disappear.

* comment bullet
</comment-right>

::: {.comment-left}
Div comment text that should disappear.
:::

Closing prose with [@dummy_ref] that should remain.
"""
    markdown_file = tmp_path / "notes.md"
    html_file = tmp_path / "notes.html"
    markdown_file.write_text(markdown_content)
    write_minimal_bibliography_and_csl(tmp_path)
    monkeypatch.setattr(
        "pydifftools.wrap_sentences.markdown_lint_issues_from_text",
        lambda *_args, **_kwargs: [],
    )

    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        run_pandoc(str(markdown_file), str(html_file), no_comments=True)
    finally:
        os.chdir(cwd)

    html_content = html_file.read_text()

    assert "Lead-in prose that should remain." in html_content
    assert "Middle sentence." in html_content
    assert "Closing prose with" in html_content
    assert "Inline comment text that should disappear." not in html_content
    assert "Block comment text that should disappear." not in html_content
    assert "Div comment text that should disappear." not in html_content
    assert 'class="comment-pin"' not in html_content
    assert "comment-overlay" not in html_content
    assert 'class="comment-right"' not in html_content
    assert 'class="comment-left"' not in html_content
    assert not (tmp_path / "comments.css").exists()
    assert not (tmp_path / "comment_toggle.js").exists()


def test_run_pandoc_keeps_no_comments_filter_without_comment_assets(
    tmp_path, monkeypatch
):
    package_dir = Path(continuous.__file__).resolve().parent
    markdown_file = tmp_path / "notes.md"
    html_file = tmp_path / "notes.html"
    active_filter = tmp_path / "comment_tags.lua"
    no_comments_text = (
        package_dir / "comment_tags_no_comments.lua"
    ).read_text()
    markdown_file.write_text("# Title\n\n<comment>hidden</comment>\n")
    active_filter.write_text(no_comments_text)

    monkeypatch.setattr(
        "pydifftools.continuous.shutil.which", lambda _name: "/usr/bin/tool"
    )
    monkeypatch.setattr(
        continuous, "confirm_restore_comment_filter", lambda _mode: False
    )

    def fake_run(command):
        with open(command[command.index("-o") + 1], "w",
                  encoding="utf-8") as fp:
            fp.write("<html><head></head><body>ok</body></html>")

    monkeypatch.setattr("pydifftools.continuous.subprocess.run", fake_run)

    run_pandoc(str(markdown_file), str(html_file))

    assert active_filter.read_text() == no_comments_text
    assert not (tmp_path / "comments.css").exists()
    assert not (tmp_path / "comment_toggle.js").exists()


def test_comment_css_arrow_geometry_constants(tmp_path):
    # Keep explicit geometry values in test constants so future style edits can
    # update one place and immediately see behavior changes in this test.
    arrow_height_px = 8
    arrow_width_px = 8
    left_arrow_width_px = 16
    bubble_separation_rem = 0.5
    overlap_shift_rem = 1
    overlay_right_shift_rem = 0.45
    overlay_rise_rem = 0.65
    inline_rise_rem = 0.35

    markdown_file = tmp_path / "notes.md"
    html_file = tmp_path / "notes.html"
    markdown_file.write_text(
        "Body [@dummy_ref].\n\n<comment>Inline bubble</comment>\n"
    )
    write_minimal_bibliography_and_csl(tmp_path)

    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        run_pandoc(str(markdown_file), str(html_file))
    finally:
        os.chdir(cwd)

    css_content = (tmp_path / "comments.css").read_text()
    js_content = (tmp_path / "comment_toggle.js").read_text()

    # Left/right pointer triangles should use the configured arrow size.
    assert "span.comment-pin > span.comment-right::before" in css_content
    assert "span.comment-pin > span.comment-left::before" in css_content
    assert ".comment-overlay.comment-right::before" in css_content
    assert ".comment-overlay.comment-left::before" in css_content
    assert ".comment-overlay.comment-margin-left" in css_content
    assert ".comment-inline-break-marker" in css_content
    assert "var(--comment-left-arrow-width)" in css_content
    assert "var(--comment-arrow-width)" in css_content
    assert "var(--comment-arrow-height)" in css_content

    # The configured css variables control arrow height/width and overlap
    # shift.
    assert f"--comment-arrow-height: {arrow_height_px}px;" in css_content
    assert f"--comment-arrow-width: {arrow_width_px}px;" in css_content
    assert (
        f"--comment-left-arrow-width: {left_arrow_width_px}px;" in css_content
    )
    assert f"--comment-overlap-shift: {overlap_shift_rem}rem;" in css_content
    assert (
        f"--comment-overlay-right-shift: {overlay_right_shift_rem}rem;"
        in css_content
    )
    assert f"--comment-overlay-rise: {overlay_rise_rem}rem;" in css_content
    assert f"--comment-inline-rise: {inline_rise_rem}rem;" in css_content

    # Bubble separation (gap) must match the configured value for both sides.
    assert f"left: {bubble_separation_rem}rem;" in css_content
    assert f"right: {bubble_separation_rem}rem;" in css_content
    assert f"--comment-gap: {bubble_separation_rem}rem;" in css_content

    # JS should convert css length variables to pixels before geometry math,
    # otherwise rem-based values do not affect rendered spacing correctly.
    assert "--comment-overlap-shift" in js_content
    assert "--comment-overlay-right-shift" in js_content
    assert "--comment-overlay-rise" in js_content
    assert "--comment-inline-rise" in js_content
    assert "--comment-gap" in js_content
    assert "function cssLengthToPx" in js_content
    assert "function cssVariableLengthPx" in js_content
    assert "SELECTOR_INLINE" in js_content
    assert "useMobileFlow" in js_content
    assert "comment-margin-left" in js_content
    assert "bubble.style.transform" in js_content
    assert "left = ax + gap + overlayRightShift" in js_content
    assert "const top = ay - overlayRise" in js_content


def test_mfs_errors_when_no_matching_markdown(tmp_path):
    (tmp_path / "notes.md").write_text("alpha\nbeta\n")

    def fake_send(_address, _search_text):
        raise ForwardSearchUnavailable("socket not ready")

    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        with patch("pydifftools.command_line.send_forward_search", fake_send):
            try:
                mfs(2, "missing.md")
                assert False, "Expected mfs to raise RuntimeError"
            except RuntimeError as exc:
                assert "No preview is listening" in str(exc)
    finally:
        os.chdir(cwd)


def test_historical_added_file_uses_git_contents():
    command = build_difftool_command(
        ["abc123", "def456"],
        DiffEntry("added.txt", 0, 0, status="A"),
        tool_cmd='gvim -d "$LOCAL" "$REMOTE"',
    )
    assert command[:2] == ["git", "difftool"]
    assert command[-4:] == ["abc123", "def456", "--", "added.txt"]


def test_historical_image_diff_keeps_both_revisions():
    command = build_image_difftool_command(
        ["abc123", "def456"],
        DiffEntry("image.png", None, None, status="A"),
    )
    assert command[-4:] == ["abc123", "def456", "--", "image.png"]


def test_run_pandoc_renders_every_header_author_and_misspelled_tags(
    tmp_path, monkeypatch
):
    # Each author color in the YAML header enables matching tags and block
    # classes; a misspelled tag is corrected, and an author it names without
    # a color is set up in the same build (here, XY).
    markdown_file = tmp_path / "notes.md"
    html_file = tmp_path / "notes.html"
    markdown_file.write_text(
        "---\nJFcolor: '#5aa2ff'\nABcolor: '#ff5aa2'\nRScolor: '#ffb85a'\n"
        "---\n\n"
        "Before <JFcom>from JF</JFcom> and <RScom-left>from RS</RScom-left>"
        " after.\n\n"
        "Text\n<ABcomm>\n  from AB\n</ABcomm>\nand\n<XYcomm>\n  from XY\n"
        "</XYcomm>\nend.\n\n"
        "::: {.ABcom-right}\nblock from AB\n:::\n"
    )
    write_minimal_bibliography_and_csl(tmp_path)
    reviews = []

    def create_xy(filename, colors, legacy):
        reviews.append(sorted(colors))
        return {
            "accepted": True,
            "replacements": {},
            "colors": {"XY": "#5affb8"},
        }

    monkeypatch.setattr(
        "pydifftools.comment_migration._migration_dialog", create_xy
    )
    monkeypatch.setattr(
        continuous, "show_markdown_fix_dialog", lambda _report: False
    )

    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        run_pandoc(str(markdown_file), str(html_file))
    finally:
        os.chdir(cwd)

    assert reviews == [["AB", "JF", "RS"]]
    assert 'XYcolor: "#5affb8"' in markdown_file.read_text()
    html_content = html_file.read_text()
    for author, color, background in [
        ("JF", "#5aa2ff", "#eaf3ff"),
        ("AB", "#ff5aa2", "#ffeaf3"),
        ("RS", "#ffb85a", "#fff6ea"),
        ("XY", "#5affb8", "#eafff6"),
    ]:
        assert re.search(
            rf"<(?:span|div)\b(?=[^>]*data-comment-author=\"{author}\")"
            rf"(?=[^>]*--comment-accent-color: {re.escape(color)};)"
            rf"(?=[^>]*background-color: {re.escape(background)};)[^>]*>",
            html_content,
        )
    assert "comm>" not in html_content
    assert 'class="comment-left"' in html_content
