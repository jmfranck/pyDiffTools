"""Word-wise conflict merging, gvim panes, and git mergetool install."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

import pytest

from pydifftools import command_line, word_merge
from pydifftools.word_merge import (
    conflict_views, find_moves, joined, merge_texts, tokenize,
)

FIXTURES = Path(__file__).parent / "fixtures" / "wmerge"


@pytest.mark.parametrize("base, local, remote, expected", [
    (
        "Hello my name is John\n",
        "Hello my name is definitely John\n",
        "Hello my name is Bob\n",
        "Hello my name is definitely Bob\n",
    ),
    (
        "Hello my name is John\n",
        "Hello my name is Mark\n",
        "Hello my name is Philip\n",
        "Hello my name is [-John][L+Mark][R+Philip]\n",
    ),
    (
        "Hello my name is John\n",
        "Hello my name is John Smith\n",
        "Hello my name is Bob\n",
        "Hello my name is Bob Smith\n",
    ),
    (
        "Hello my name is John\n",
        "Hello my name is Bob\n",
        "Hello my name is Bob\n",
        "Hello my name is Bob\n",
    ),
    ("one two\nthree four\n", "one 2\nthree four\n",
     "one two\nthree 4\n", "one 2\nthree 4\n"),
    # brackets with too few unchanged words between them are joined
    (
        "a b c d e f g\n",
        "a L1 c L2 e L3 g\n",
        "a R1 c R2 e R3 g\n",
        "a [-b c d e f][L+L1 c L2 e L3][R+R1 c R2 e R3] g\n",
    ),
    # line breaks that matter (around headers) survive word merging
    (
        "# A\n\ntext one two\n",
        "# A\n\ntext one three\n",
        "# B\n\ntext one two\n",
        "# B\n\ntext one three\n",
    ),
    # a rewrapped line keeps the new line breaks
    (
        "one two three four\nfive six\n",
        "one two\nthree four five six\n",
        "one two three four\nfive seven\n",
        "one two\nthree four five seven\n",
    ),
])
def test_merge_texts(base, local, remote, expected):
    assert merge_texts(base, local, remote) == expected


def test_multiline_bracket_parts_start_on_new_lines():
    assert merge_texts(
        "keep this\nalpha beta\ngamma delta\nkeep that\n",
        "keep this\nepsilon zeta\neta theta\nkeep that\n",
        "keep this\niota kappa\nlambda mu\nkeep that\n",
    ) == (
        "keep this\n[-alpha beta\ngamma delta]\n"
        "[L+epsilon zeta\neta theta]\n"
        "[R+iota kappa\nlambda mu]\nkeep that\n"
    )


def test_edited_move_carries_both_sides_edits():
    base = (
        "# Top\n\nIntro words stay here.\n\n"
        "The moved paragraph has quite a few words in it.\n\n"
        "# End\n\nClosing words stay too.\n"
    )
    local = (
        "# Top\n\nIntro words stay here.\n\n"
        "# End\n\nClosing words stay too.\n\n"
        "The moved paragraph has quite many words in it.\n"
    )
    remote = base.replace("a few words", "a few nice words")
    # the source keeps only a numbered tag; the target holds the text
    assert merge_texts(base, local, remote) == (
        "# Top\n\nIntro words stay here.\n\n"
        "[L →m00]\n\n"
        "# End\n\nClosing words stay too.\n\n"
        "[L m00→ The moved paragraph has quite"
        " [-a few][L+many][R+a few nice] words in it.]\n"
    )


def test_light_edits_shown_inline_against_a_rewrite():
    base = ("Start here. alpha beta gamma delta epsilon zeta eta theta"
            " iota kappa. End here.\n")
    local = base.replace("delta", "DELTA")
    remote = ("Start here. completely new words replace that whole"
              " sentence now. End here.\n")
    assert merge_texts(base, local, remote) == (
        "Start here. [R-alpha beta gamma [L-delta][L+DELTA] epsilon zeta"
        " eta theta iota kappa.][R+completely new words replace that"
        " whole sentence now.] End here.\n"
    )


def test_light_edits_shown_inline_against_a_deletion():
    base = ("Start here. alpha beta gamma delta epsilon zeta eta theta"
            " iota kappa. End here.\n")
    remote = "Start here. End here.\n"
    assert not find_moves(tokenize(base)[1], tokenize(remote)[1])
    assert merge_texts(
        base, base.replace("delta", "DELTA"), remote,
    ) == (
        "Start here. [R-alpha beta gamma [L-delta][L+DELTA] epsilon zeta"
        " eta theta iota kappa.] End here.\n"
    )


@pytest.mark.parametrize("remove_number", [False, True])
@pytest.mark.parametrize("deleting_side", ["L", "R"])
def test_hidden_comment_reflow_does_not_mark_retained_prose(
    remove_number, deleting_side,
):
    opening = "A stable sentence introduces the conclusion.\n\n"
    retained = (
        "<JFcom>\n  Please compare both sets of samples.\n</JFcom>\n"
        "For both sets of samples, the two methods agree.\n\n"
    )
    note = (
        "<!--RS: These notes repeat details from earlier.\n"
        "  1. The effects were small\n     and depended on the reference.\n"
        "  2. The final analysis compares both sets of samples.\n-->\n\n"
    )
    ending = "## Discussion\n\nThe results are outside this note.\n"
    local = opening + "**Check the location.**\n\n" + retained + ending
    reflowed = note.replace("were small\n     and", "\n\twere small and")
    if remove_number:
        reflowed = reflowed.replace("  2. The", "  The")
    remote = opening + retained + reflowed + ending
    left, right = (local, remote) if deleting_side == "L" else (remote, local)
    other = "R" if deleting_side == "L" else "L"
    proposal = merge_texts(opening + retained + note + ending, left, right)
    if remove_number:
        assert retained + f"[{deleting_side}-<!--RS:" in proposal
        assert f"[{other}-2.]" in proposal
        assert f"[{other}+" not in proposal
    else:
        assert proposal == local


def test_comment_conversion_shows_both_wrapper_edits_inside_deletion():
    opening = "These are unchanged opening words here.\n\n"
    note = "The note has unchanged words about the data and results."
    ending = "\n\nThis is the next paragraph with distinct words.\n"
    base = opening + "<JFcom>\n" + note + "\n</JFcom>" + ending
    local = opening + ending.lstrip("\n")
    remote = opening + "<!--\n" + note + "\n-->" + ending
    proposal = merge_texts(base, local, remote)
    assert re.search(r"\[L-\s*\[R-<JFcom>", proposal)
    assert "[R+<!--]" in proposal and "[R+-->]" in proposal


def test_retained_passage_is_neither_deleted_nor_readded(monkeypatch):
    opening = "The experiment concluded this week.\n\n"
    retained = (
        "Keep this passage because the original figures provide reliable "
        "measurements at every temperature.\n\n"
    )
    note = (
        "<!--RS: A shorter draft said Keep this passage before the final "
        "slides. 2. Another note about the old instrument. -->\n\n"
    )
    ending = "## Discussion\n\nA later section describes the next steps.\n"
    base = opening + retained + note + ending
    local = opening + "**Please review the wording.**\n\n" + retained + ending
    remote = opening + retained + note.replace("2. ", "") + ending
    old = [t[0] for t in tokenize(base)[1]]
    new = [t[0] for t in tokenize(local)[1]]
    source = old.index("Keep")
    quotation = old.index("Keep", source + 1)
    destination = new.index("Keep")
    tail = old.index("##")
    new_tail = new.index("##")
    original_diff = word_merge.minimal_opcodes

    def misleading_diff(before, after):
        if before != old or after != new:
            return original_diff(before, after)
        # Reproduce the bad alignment observed on the full RM_ESR file.
        # The opening words are paired to a quotation in the deleted note.
        return [
            ("equal", 0, source, 0, source),
            ("replace", source, quotation, source, destination),
            ("equal", quotation, quotation + 3, destination, destination + 3),
            ("replace", quotation + 3, tail, destination + 3, new_tail),
            ("equal", tail, len(old), new_tail, len(new)),
        ]

    monkeypatch.setattr(word_merge, "minimal_opcodes", misleading_diff)
    proposal = merge_texts(base, local, remote)
    assert proposal.startswith(local.removesuffix(ending) + "[L-<!--RS:")
    assert proposal.count(retained.strip()) == 1
    assert "[L+" not in proposal
    assert re.findall(r"\[R[+-][^\]]*\]", proposal) == ["[R-2.]"]


@pytest.mark.parametrize("remove_break", [False, True])
@pytest.mark.parametrize("reflow_side", ["L", "R"])
@pytest.mark.parametrize("hidden", [False, True])
def test_indented_soft_line_break_is_not_a_word_edit(
    remove_break, reflow_side, hidden,
):
    source = "The control showed a substantial increase in signal.\n"
    wrapped = source.replace("substantial increase", "substantial\n  increase")
    base, reflowed = (wrapped, source) if remove_break else (source, wrapped)
    edited = base.replace("increase", "decrease")
    if hidden:
        base, reflowed, edited = (
            "<!--RS: " + text.rstrip("\n") + " -->\n"
            for text in (base, reflowed, edited)
        )
    local, remote = ((reflowed, edited) if reflow_side == "L"
                     else (edited, reflowed))
    assert merge_texts(base, local, remote).split() == edited.split()


@pytest.mark.parametrize("fence", [False, True])
def test_indented_structural_break_is_preserved(fence):
    before = "alpha beta\n"
    after = "alpha\n  beta\n" if fence else "alpha\n\n  beta\n"
    if fence:
        before, after = ("```\n" + text + "```\n" for text in (before, after))
    assert [t[0] for t in tokenize(before)[1]] != [
        t[0] for t in tokenize(after)[1]
    ]
    assert merge_texts(before, after, before) == after


def test_structural_edit_inside_move_is_applied_without_edit_markers():
    block = (
        "```\nalpha bravo charlie delta echo foxtrot golf hotel india "
        "juliet kilo.\n```\n\n"
    )
    stationary = (
        "# Stable\n\nA stationary section has enough unique words to anchor "
        "its original position even as surrounding material changes.\n\n"
        "# More\n\nA second section documents the conclusions.\n\n"
    )
    base = block + stationary
    local = stationary + block
    remote = base.replace("echo foxtrot", "echo\n  foxtrot")
    assert [t[0] for t in tokenize(base)[1]] != [
        t[0] for t in tokenize(remote)[1]
    ]
    proposal = merge_texts(base, local, remote)
    assert "[L m00→ alpha bravo charlie delta echo\n  foxtrot" in proposal
    assert "[R-" not in proposal and "[R+" not in proposal


def test_incompatible_structural_edits_are_marked():
    base = "```\nalpha beta\n```\n"
    local = base.replace("alpha beta", "alpha\n  beta")
    remote = base.replace("alpha beta", "alpha\n\n  beta")
    proposal = merge_texts(base, local, remote)
    assert "[L+\n  ]" in proposal and "[R+\n\n  ]" in proposal


def test_unedited_move_is_silent():
    base = (
        "# Top\n\nIntro words stay here.\n\n"
        "The moved paragraph has quite a few words in it.\n\n"
        "# End\n\nClosing words stay too.\n"
    )
    local = (
        "# Top\n\nIntro words stay here.\n\n"
        "# End\n\nClosing words stay too.\n\n"
        "The moved paragraph has quite a few words in it.\n"
    )
    remote = base.replace("Closing words", "Final words")
    assert merge_texts(base, local, remote) == local.replace(
        "Closing words", "Final words"
    )


def test_move_extends_past_first_plausible_repeated_phrase():
    before = (
        "delta echo foxtrot delta echo alfa bravo alfa bravo bravo echo echo "
        "echo bravo bravo bravo echo echo delta echo foxtrot "
        "charlie bravo echo"
    )
    after = before.replace("foxtrot delta echo", "foxtrot new charlie", 1)
    sections = [
        f"### Heading {i}\n\n"
        + " ".join(f"original{i}{j}" for j in range(14)) + "\n\n"
        for i in range(4)
    ]
    old = tokenize(sections[0] + before + "\n\n" + "".join(sections[1:]))[1]
    new = tokenize("".join(sections[:3]) + after + "\n\n" + sections[3])[1]
    [(a, b, c, d)] = find_moves(old, new)
    assert joined(old[a:b]) == before
    assert joined(new[c:d]) == after


@pytest.mark.parametrize("agreed_destination", [False, True])
def test_two_sided_move_marks_competing_destinations(agreed_destination):
    passage = "Alpha bravo charlie delta echo foxtrot golf hotel india."
    sections = [
        f"### Section {i}\n\n"
        + " ".join(f"word{i}{j:02}" for j in range(14)) + ".\n\n"
        for i in range(6)
    ]
    base = "".join(sections[:3]) + passage + "\n\n" + "".join(sections[3:])
    local = sections[0] + passage + "\n\n" + "".join(sections[1:])
    remote = local if agreed_destination else (
        "".join(sections[:5]) + passage + "\n\n" + sections[5]
    )
    proposal = merge_texts(base, local, remote)
    if agreed_destination:
        assert proposal.split() == local.split()
    else:
        assert f"[L m00→ {passage}]" in proposal
        assert f"[-{passage}][L+[L →m00]][R+[R →m01]]" in proposal
        assert f"[R m01→ {passage}]" in proposal


def test_bracketed_parts_keep_brackets_balanced():
    # a clash inside a citation is widened to the whole citation, so no
    # merge bracket holds a lone "]"
    assert merge_texts(
        "see [@Van; @Bai; @Sim] here.\n",
        "see [@Van; @Bai; @Sims] here.\n",
        "see [@Van; @Bai; @Simo] here.\n",
    ) == (
        "see [-[@Van; @Bai; @Sim]][L+[@Van; @Bai; @Sims]]"
        "[R+[@Van; @Bai; @Simo]] here.\n"
    )


def test_clashing_insertions_at_line_end_stay_on_the_line():
    assert merge_texts(
        "Low as 243 K.\nNext line.\n",
        "Low as 243 K. More.\nNext line.\n",
        "Low as 243 K. Less.\nNext line.\n",
    ) == "Low as 243 K. [L+More.][R+Less.]\nNext line.\n"


def test_merge_restores_draft_whitespace_around_added_clause():
    base = (
        "to the cold-shedding process in order to\n"
        "shrink from the larger size\n"
        "that hosts more mobile water to the smaller size that\n"
        "hosts only unfreezable,\n"
        "relatively immobile water.\n"
    )
    local = base.replace(
        "that hosts more mobile water",
        "hosts more mobile water (and therefore SP)",
    )
    remote = base.replace("relatively immobile", "relatively immobilized")
    draft = (
        "to the cold-shedding process in order to\n"
        "shrink from the larger size that\n"
        "hosts more mobile water (and therefore SP)\n"
        "to the smaller size that hosts only\n"
        "unfreezable,\n"
        "relatively immobile water.\n"
    )
    merged = (
        "<<<<<<< local\nlocal text\n||||||| base\n"
        + draft
        + "=======\nremote text\n>>>>>>> remote\n"
    )
    assert merge_texts(base, local, remote, merged=merged) == (
        "to the cold-shedding process in order to\n"
        "shrink from the larger size\n"
        "hosts more mobile water (and therefore SP)\n"
        "to the smaller size that hosts only\n"
        "unfreezable, relatively immobilized water.\n"
    )


def test_recorded_conflict():
    """A real manuscript conflict: local moved several (edited) passages
    into and out of conflicted regions while remote edited them in
    place; see proposed representation agreed for wmerge."""
    def read(name):
        return (FIXTURES / name).read_text(encoding="utf-8")

    assert merge_texts(
        read("base.md"), read("local.md"), read("remote.md"),
        merged=read("merged.md"),
    ) == read("expected.md")


@pytest.mark.parametrize("moving_side", ["L", "R"])
@pytest.mark.parametrize("move", [True, False])
def test_conflict_draft_keeps_move_or_genuine_repetition(
    tmp_path, moving_side, move,
):
    paragraph = (
        "The moved paragraph has enough unique words to identify this "
        "particular passage securely.\n\n"
    )
    intro = "# Sources\n\nIntroductory words anchor this section.\n\n"
    between = (
        "Keep these different words between sections so the destination "
        "remains outside the conflict.\n\n# Destination\n\n"
    )
    ending = "Unrelated words anchor the end of the entire manuscript.\n"
    base = intro + paragraph + between + ending
    variant = paragraph.replace("securely", "elsewhere")
    edited = paragraph.replace("particular", "specific")
    mover = intro + ("" if move else edited) + between + variant + ending
    other = base.replace("particular", "same")
    local, remote = (mover, other) if moving_side == "L" else (other, mover)
    for name, text in (("local", local), ("base", base), ("remote", remote)):
        (tmp_path / name).write_text(text)
    result = subprocess.run(
        ["git", "merge-file", "--diff3", "-p", "local", "base", "remote"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert result.returncode == 1
    assert conflict_views(result.stdout)[0] == (
        intro + paragraph + between + variant + ending
    )
    draft, proposal = merge_texts(
        base, local, remote, merged=result.stdout, with_draft=True,
    )
    assert draft == (
        intro + ("" if move else paragraph) + between + variant + ending
    )
    if move:
        assert f"[{moving_side} →m00]" in proposal
        assert f"[{moving_side} m00→ The moved paragraph" in proposal
    else:
        assert "→m" not in proposal
        assert variant in proposal


def test_conflict_views():
    draft, spans = conflict_views(
        "top\n<<<<<<< HEAD\nlocal\n||||||| base\nbase text\n"
        "=======\nremote\n>>>>>>> other\nbottom\n"
    )
    assert draft == "top\nbase text\nbottom\n"
    assert [draft[a:b] for a, b in spans] == ["base text\n"]


def test_merge_style_conflict_explains_diff3():
    with pytest.raises(ValueError, match="merge.conflictstyle diff3"):
        conflict_views("<<<<<<< HEAD\na\n=======\nb\n>>>>>>> other\n")


def git(*args):
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def conflicted_repo(tmp_path, monkeypatch):
    """A repository with a diff3 conflict and a scripted stand-in gvim."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "global.config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv(
        "PYDIFFTOOLS_UPDATE_CHECK_LAST_RAN_UTC_DATE",
        time.strftime("%Y-%m-%d", time.gmtime()),
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # {{{ gvim -d -f -S SCRIPT DRAFT MERGED: copy MERGED over DRAFT when
    #     WMERGE_TEST_EDIT is set, after checking the dS mapping script
    gvim = bin_dir / "gvim"
    gvim.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "args = sys.argv[1:]\n"
        "assert args[:3] == ['-d', '-f', '-S'], args\n"
        "script = open(args[3], encoding='utf-8').read()\n"
        "assert 'dS' in script and '<buffer>' in script\n"
        "if os.environ.get('WMERGE_TEST_SCRIPT'):\n"
        "    import shutil\n"
        "    shutil.copy(args[3], os.environ['WMERGE_TEST_SCRIPT'])\n"
        "if os.environ.get('WMERGE_TEST_RESOLUTION'):\n"
        "    from pathlib import Path\n"
        "    Path(args[4]).write_bytes(\n"
        "        Path(os.environ['WMERGE_TEST_RESOLUTION']).read_bytes())\n"
        "elif os.environ.get('WMERGE_TEST_EDIT'):\n"
        "    text = open(args[5], encoding='utf-8').read()\n"
        "    open(args[4], 'w', encoding='utf-8').write(text)\n"
    )
    gvim.chmod(0o755)
    # }}}
    launcher = bin_dir / "pydifft"
    launcher.write_text(
        f"#!{sys.executable}\n"
        "from pydifftools.command_line import main\nmain()\n"
    )
    launcher.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1]))
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    git("init", "--initial-branch=main")
    git("config", "user.name", "Test Author")
    git("config", "user.email", "test@example.invalid")
    git("config", "merge.conflictstyle", "diff3")
    Path("story.md").write_text("Hello my name is John\n")
    git("add", "story.md")
    git("commit", "-m", "base")
    git("checkout", "-b", "other")
    Path("story.md").write_text("Hello my name is Bob\n")
    git("commit", "-am", "remote")
    git("checkout", "main")
    Path("story.md").write_text("Hello my name is definitely John\n")
    git("commit", "-am", "local")
    assert subprocess.run(["git", "merge", "other"],
                          capture_output=True).returncode
    return work


def test_wmerge_resolves_and_stages_edited_draft(
    conflicted_repo, monkeypatch,
):
    monkeypatch.setenv("WMERGE_TEST_EDIT", "1")
    command_line.main(["wmerge"])
    assert Path("story.md").read_text() == "Hello my name is definitely Bob\n"
    assert git("status", "--short") == "M  story.md"


def test_wmerge_unchanged_draft_stays_conflicted(conflicted_repo):
    before = Path("story.md").read_text()
    with pytest.raises(SystemExit) as exc:
        command_line.main(["wmerge", "story.md"])
    assert exc.value.code == 1
    assert Path("story.md").read_text() == before
    assert git("status", "--short") == "UU story.md"


def test_installed_mergetool(conflicted_repo, monkeypatch, capsys):
    command_line.main(["--add_to_git", "wmerge"])
    assert git(
        "config", "--global", "--get", "mergetool.pydifft.cmd"
    ) == 'pydifft wmerge "$MERGED"'
    assert git("config", "--global", "--get", "alias.wmerge")
    assert "git mergetool -t pydifft" in capsys.readouterr().out
    monkeypatch.setenv("WMERGE_TEST_EDIT", "1")
    git("mergetool", "--no-prompt", "-t", "pydifft")
    assert Path("story.md").read_text() == "Hello my name is definitely Bob\n"
    assert git("status", "--short", "--", "story.md") == "M  story.md"


def test_mergetool_stages_exact_indented_left_edit(
    conflicted_repo, monkeypatch, tmp_path,
):
    command_line.main(["--add_to_git", "wmerge"])
    resolution = tmp_path / "resolution.md"
    expected = b"Hello, my name is\n  definitely Bob.\n\nI kept this edit.\n"
    resolution.write_bytes(expected)
    monkeypatch.setenv("WMERGE_TEST_RESOLUTION", str(resolution))
    git("mergetool", "--no-prompt", "-t", "pydifft")
    assert Path("story.md").read_bytes() == expected
    assert subprocess.check_output(["git", "show", ":story.md"]) == expected
    assert not git("ls-files", "-u", "--", "story.md")


def test_install_sets_diff3_only_when_needed(conflicted_repo):
    git("config", "--global", "merge.conflictstyle", "zdiff3")
    command_line.main(["--add_to_git", "wmerge"])
    assert git(
        "config", "--global", "--get", "merge.conflictstyle"
    ) == "zdiff3"
    git("config", "--global", "--unset", "merge.conflictstyle")
    command_line.main(["--add_to_git", "wmerge"])
    assert git(
        "config", "--global", "--get", "merge.conflictstyle"
    ) == "diff3"


@pytest.mark.skipif(shutil.which("vim") is None, reason="needs vim")
def test_gvim_script_marks_and_dS(conflicted_repo, monkeypatch, tmp_path):
    script = tmp_path / "wmerge.vim"
    monkeypatch.setenv("WMERGE_TEST_SCRIPT", str(script))
    with pytest.raises(SystemExit):
        command_line.main(["wmerge", "story.md"])
    other = tmp_path / "other.md"
    other.write_text("x\n")

    def vim(text, *commands):
        target = tmp_path / "t.md"
        target.write_text(text, encoding="utf-8")
        subprocess.run(
            ["vim", "-N", "-u", "NONE", "-i", "NONE", "-Es", "-d",
             str(target), str(other), "-S", str(script),
             *[a for c in commands for a in ("-c", c)],
             "-c", "1wincmd w", "-c", "w", "-c", "qa!"],
            check=True, timeout=30,
        )
        return target.read_text(encoding="utf-8")

    # dS finds the matching "]" past quotes and nested brackets, skips
    # brackets that do not enclose the cursor, and drops the tag
    for text, column, expected in [
        ('(was [R-"SW!][R+"SW:] as" before)\n', 7,
         '(was "SW![R+"SW:] as" before)\n'),
        ("x [L+see (a [b] c)] y\n", 4, "x see (a [b] c) y\n"),
        ("x [L m0f→ moved [L-John][L+Bob] text] y\n", 36,
         "x moved [L-John][L+Bob] text y\n"),
        ("y [R →m0a] z\n", 4, "y  z\n"),
    ]:
        assert vim(text, f"call cursor(1, {column})", "normal dS") \
            == expected
    # each tag and its matching "]" are highlighted
    marks = tmp_path / "marks.txt"
    vim(
        'a [L m00→ x [R-"q] y\n(z)] [-p [q] r]\n',
        "call writefile(map(getmatches(), "
        f"'string([v:val.pos1, v:val.pos2])'), '{marks}')",
    )
    assert marks.read_text().split("\n")[:3] == [
        "[[1, 3, 10], [2, 4, 1]]",
        "[[1, 15, 3], [1, 20, 1]]",
        "[[2, 6, 2], [2, 15, 1]]",
    ]
