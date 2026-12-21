"""Regression cases for the shared word/whitespace alignment pipeline."""

import pytest
from pathlib import Path

from pydifftools.line_alignment import align_line_breaks, minimal_opcodes
from pydifftools import line_alignment
from pydifftools import wrap_sentences
from pydifftools.match_spaces import run
from pydifftools.wrap_sentences import (
    autofix_markdown_file,
    check_prose,
    markdown_lint_issues_from_text,
    wrap_prose,
)


def test_alignment_restores_caption_breaks_without_editing_image_syntax():
    reference = (
        "![The field changes near the sample on the cavity axis.]"
        '(media/field.png "Field amplitude"\n)'
        '{#fig:field width="7in"}\n'
    )
    expected = reference.replace("Field amplitude", "Field  amplitude")
    current = expected.replace("cavity axis", "cavity\naxis")

    assert wrap_prose(current, 79) == expected
    assert markdown_lint_issues_from_text(expected, 79) == []
    for result in reversed(align_line_breaks(reference, current, width=79)):
        current = (
            current[:result["start"]] + result["aligned"]
            + current[result["stop"]:]
        )
    assert current == expected


def test_minimal_word_diff_with_ambiguous_matches(monkeypatch):
    # SequenceMatcher retains only "t" here; a minimal edit retains "de".
    # The user's surrounding/inter-hunk context setting must not merge edits.
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "diff.interHunkContext")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "20")
    before, after = list("tide"), list("diet")
    operations = minimal_opcodes(before, after)
    cost = sum(
        (b - a) + (d - c) for op, a, b, c, d in operations if op != "equal"
    )
    assert cost == 4
    for op, a, b, c, d in operations:
        if op == "equal":
            assert before[a:b] == after[c:d]


def test_partial_matching_lines_restore_whitespace_first(tmp_path):
    reference = "First\talpha beta\nSecond  gamma delta\n"
    current = "First changed alpha beta Second changed gamma delta\n"
    expected = "First\tchanged alpha beta\nSecond  changed gamma delta\n"
    (result,) = align_line_breaks(reference, current)
    assert result["aligned"] == expected
    assert result["aligned"].split() == current.split()
    old, new = tmp_path / "old.md", tmp_path / "new.md"
    old.write_text(reference)
    new.write_text(current)
    run([str(old), str(new)])
    assert new.read_text() == expected
    run([str(old), str(new)])
    assert new.read_text() == expected


def test_wmatch_restores_line_breaks_after_literal_dollar(tmp_path):
    old, new = tmp_path / "reference.md", tmp_path / "target.md"
    old.write_text(
        "Determine the ^17^O $\\pi/2$\npulse for each sample.\n"
    )
    new.write_text(
        "Determine the ^17^O$ $\\pi/2$ pulse for each\nsample.\n"
    )

    run([str(old), str(new)])

    assert new.read_text() == (
        "Determine the ^17^O$ $\\pi/2$\npulse for each sample.\n"
    )


def test_wmatch_aligns_comment_interiors_and_edges(tmp_path):
    # git gd rewraps the old copy against the new one, so comment layout
    # must follow the reference just like prose does.
    reference = (
        "In particular,\n"
        "<!-- The previous topic sentence was very vague,\n"
        "so I replaced it-->\n"
        "<!-- and I had to role it back, because it missed\n"
        "the main point:\n"
        "If we had formed stable ice, we would have\n"
        "released heat-->\n"
        "Considering these results in terms of\n"
        "previous literature helps to form a more\n"
    )
    current = (
        reference.replace("very vague,\n", "very\nvague, ")
        .replace("back, because", "back,\nbecause")
        .replace("missed\nthe", "missed the")
        .replace("ice, we", "ice,\nwe")
        .replace("have\nreleased", "have released")
        .replace("-->\nConsidering", "--> Considering")
    )
    old, new = tmp_path / "reference.md", tmp_path / "target.md"
    old.write_text(reference)
    new.write_text(current)

    run([str(old), str(new)])

    assert new.read_text() == reference


@pytest.mark.parametrize("style,ending", [("|-", "\n"), (">2-", "\r\n")])
def test_wmatch_matches_yaml_abstract_prose(tmp_path, style, ending):
    old, new = tmp_path / "reference.md", tmp_path / "target.md"
    reference = (
        f"---\ntitle: Reference\nabstract: {style}\n"
        "  The first part describes the method\n"
        "  and shows two important results.\n"
        "  A second example has a different outcome.\n"
        "notes: |-\n  Separate metadata\n  stays separate.\n"
        "...\n\nBody text.\n"
    )
    expected = (
        reference.replace("title: Reference", "title: Target")
        .replace("shows two", "shows three")
        .replace("metadata\n  stays", "metadata stays")
    )
    current = (
        expected.replace("the method\n  and", "the method and")
        .replace("important results.", "important\n\tresults.")
    )
    old.write_bytes(reference.encode())
    new.write_bytes(current.replace("\n", ending).encode())

    run([str(old), str(new)])
    assert new.read_bytes() == expected.replace("\n", ending).encode()
    assert old.read_bytes() == reference.encode()


@pytest.mark.parametrize("reference,current,expected", [
    (
        "- An earlier item.\n"
        "- > This quote has a line break\n"
        "  > exactly here.\n"
        "- A later item.\n",
        "+ An earlier item.\n"
        "+ An inserted item.\n"
        "+ > This quote has a line break exactly here.\n"
        "+ A later item.\n",
        "+ An earlier item.\n"
        "+ An inserted item.\n"
        "+ > This quote has a line break\n"
        "  > exactly here.\n"
        "+ A later item.\n",
    ),
    (
        "> 7. First line ends here\n"
        ">    and the list item continues.\n"
        ">\n"
        "> The last paragraph stays put.\n",
        "> 2. First line ends here and the list item continues.\n"
        ">\n"
        ">The last paragraph stays put.\n",
        "> 2. First line ends here\n"
        ">    and the list item continues.\n"
        ">\n"
        ">The last paragraph stays put.\n",
    ),
    (
        "abstract: This is body text.\n\n"
        "> First part of the quote\n> followed by the rest.\n",
        "abstract: This is body text.\n\n"
        "> First part of the quote followed by\nthe rest.\n",
        "abstract: This is body text.\n\n"
        "> First part of the quote\nfollowed by the rest.\n",
    ),
])
def test_wmatch_restores_nested_markdown_prefixes(
    tmp_path, reference, current, expected,
):
    old, new = tmp_path / "reference.md", tmp_path / "target.md"
    old.write_text(reference)
    new.write_text(current)
    run([str(old), str(new)])
    assert new.read_text() == expected
    run([str(old), str(new)])
    assert new.read_text() == expected


@pytest.mark.parametrize("reference,current", [
    (
        r"the TEMPO-SO~4~ probe ($32.9;\text{kJ}/\text{mol}$"
        "(@fig:DodecaTSO4TempCycle, blue),\nwhich\n",
        r"the TEMPO-SO~4~ probe ($32.9;\text{kJ}/\text{mol}$"
        " (@fig:DodecaTSO4TempCycle, blue),\nwhich\n",
    ),
    (
        r"the TEMPO-SO~4~ probe inside small RMs dispersed in"
        "\ndodecane ($32.9;\\text{kJ}/\\text{mol}$ : "
        "@fig:DodecaTSO4TempCycle, blue),\nwhich\n",
        r"the TEMPO-SO~4~ probe inside small RMs dispersed in"
        "\ndodecane ($32.9;\\text{kJ}/\\text{mol}$: "
        "@fig:DodecaTSO4TempCycle, blue),\nwhich\n",
    ),
    ("First $x$ (reference).\n", "First $x$(reference).\n"),
    ("First $x$: reference.\n", "First $x$ : reference.\n"),
    ("First words continue here.\n", "First words  \ncontinue here.\n"),
    ("A long unchanged introductory line stays here.\n"
     "First words\\\ncontinue here.\n",
     "A long unchanged introductory line stays here.\n"
     "First words\\ continue here.\n"),
    ("Keep ordinary spaces.\n", "Keep\u00a0ordinary\u2004spaces.\n"),
    (r"Use $\text{a,b}$ here." + "\n",
     r"Use $\text{a, b}$ here." + "\n"),
    (r"Use $\text{a, b}$ here." + "\n",
     r"Use $\text{a,b}$ here." + "\n"),
    (r"Use $\text{a,{b,c}}$ here." + "\n",
     r"Use $\text{a, {b, c}}$ here." + "\n"),
    (r"Use $\text{a \text{b} c,d}$ here." + "\n",
     r"Use $\text{a \text{b} c, d}$ here." + "\n"),
    (r"Use $\alpha{}b$ here." + "\n",
     r"Use $\alpha b$ here." + "\n"),
    (r"Use $\custom{a,b}$ here." + "\n",
     r"Use $\custom{a, b}$ here." + "\n"),
    ("Use $<!-- hidden words -->$ here.\n",
     "Use $<!--hidden words-->$ here.\n"),
])
def test_rendered_spacing_survives_shared_alignment_and_wmatch(
    tmp_path, reference, current,
):
    for result in align_line_breaks(reference, current, width=1000):
        assert result["aligned"] == result["before"]
    old, new = tmp_path / "old.md", tmp_path / "new.md"
    old.write_text(reference)
    new.write_text(current)
    run([str(old), str(new)], wrapnumber=1000)
    assert new.read_text() == current


def test_removed_hard_break_is_not_restored_by_alignment(tmp_path):
    reference = "First words  \ncontinue here.\n"
    current = "First words continue here.\n"
    (result,) = align_line_breaks(reference, current)
    assert "  \n" not in result["aligned"]
    old, new = tmp_path / "old.md", tmp_path / "new.md"
    old.write_text(reference)
    new.write_text(current)
    run([str(old), str(new)])
    assert "  \n" not in new.read_text()


@pytest.mark.parametrize("context", ["{}", "Use ${}$ here."])
@pytest.mark.parametrize("before,after", [
    ("alpha,beta", "alpha, beta"),
    ("alpha, beta", "alpha,beta"),
    ("alpha(beta)", "alpha (beta)"),
    ("alpha (beta)", "alpha(beta)"),
    ("alpha:beta", "alpha :beta"),
    ("alpha :beta", "alpha:beta"),
])
def test_alignment_preserves_last_space_everywhere(
    tmp_path, context, before, after,
):
    reference = context.format(before) + "\n"
    current = context.format(after) + "\n"
    for result in align_line_breaks(reference, current):
        assert result["aligned"] == result["before"]
    old, new = tmp_path / "old.md", tmp_path / "new.md"
    old.write_text(reference)
    new.write_text(current)
    run([str(old), str(new)])
    assert new.read_text() == current


def test_extra_spaces_and_presentation_margins_can_be_cleaned(tmp_path):
    reference = "Keep one separator here.\n"
    current = " Keep   one \t separator here.\n"
    (result,) = align_line_breaks(reference, current, width=79)
    assert result["aligned"] == reference
    old, new = tmp_path / "old.md", tmp_path / "new.md"
    old.write_text(reference)
    new.write_text(current)
    run([str(old), str(new)])
    assert new.read_text() == reference
    new.write_text(reference.rstrip("\n") + " \n")
    autofix_markdown_file(new, wrapnumber=79)
    assert new.read_text() == reference


def test_cpb_preserves_rendered_spacing_while_restoring_source_breaks(
    tmp_path,
):
    import subprocess

    reference = (
        "A probe inside small RMs\ndispersed in dodecane "
        "($32.9;\\text{kJ}/\\text{mol}$ : @fig:cycle, blue),\nwhich\n"
    )
    current = reference.replace("RMs\ndispersed", "RMs dispersed").replace(
        "$ :", "$:"
    )
    path = tmp_path / "source.md"
    subprocess.run(["git", "init", str(tmp_path)], check=True,
                   capture_output=True)
    path.write_text(reference)
    subprocess.run(["git", "-C", str(tmp_path), "add", "source.md"],
                   check=True, capture_output=True)
    path.write_text(current)
    autofix_markdown_file(path, wrapnumber=1000, git_index=True)
    assert path.read_text() == reference.replace("$ :", "$:")


@pytest.mark.parametrize("old_prefix,new_prefix", [
    ("", " "), ("  ", ""), (" ", "   "),
])
@pytest.mark.parametrize("body", ["Stable.\n", "Same words changed here.\n"])
def test_presentation_indentation_restores_matching_line_starts(
    old_prefix, new_prefix, body,
):
    reference = old_prefix + body.replace("changed", "original")
    current = new_prefix + body
    (result,) = align_line_breaks(reference, current, width=79)
    assert result["aligned"] == old_prefix + body
    assert all(
        item["aligned"] == item["before"]
        for item in align_line_breaks(reference, result["aligned"], width=79)
    )


def test_leading_indentation_edits_do_not_overlap_whitespace_restoration():
    reference = "  Same words\n  continue here.\n"
    current = " Same  words\n continue here.\n"
    (result,) = align_line_breaks(reference, current, width=79)
    assert result["aligned"] == reference


@pytest.mark.parametrize("reference,current", [
    ("Code words.\n", "    Code words.\n"),
    ("    Code words.\n", " Code words.\n"),
    ("\tCode words.\n", "Code words.\n"),
    ("- Parent.\n  - Child.\n", "- Parent.\n   - Child.\n"),
    ("- Item.\n\n  Continuation.\n", "- Item.\n\n   Continuation.\n"),
    ("> Quote.\n", " > Quote.\n"),
    ("> First.\n continuation.\n", "> First.\n  continuation.\n"),
    ("```\n Code.\n```\n", "```\n  Code.\n```\n"),
    ("Introduction.\n\n  Indented paragraph.\n",
     "Introduction.\n\n Indented paragraph.\n"),
    ("Introduction.\n\n Indented paragraph.\n",
     "Introduction.\n\n  Indented paragraph.\n"),
])
def test_structural_indentation_is_preserved(reference, current):
    assert all(
        result["aligned"] == result["before"]
        for result in align_line_breaks(reference, current, width=79)
    )


@pytest.mark.parametrize("old_prefix,new_prefix", [
    ("", "    "), ("\t", " "), ("    ", ""),
])
def test_indentation_inside_comment_restores_baseline(old_prefix, new_prefix):
    reference = "<!--\n" + old_prefix + "Hidden words.\n-->\n"
    current = "<!--\n" + new_prefix + "Hidden words.\n-->\n"
    (result,) = align_line_breaks(reference, current, width=79)
    assert (
        current[:result["start"]] + result["aligned"]
        + current[result["stop"]:]
    ) == reference


@pytest.mark.parametrize("reference,current", [
    (
        "<!--same hidden\nwords-->Visible prose.\n",
        "<!--same\nhidden words-->Visible prose.\n",
    ),
    (
        "Intro <!-- hidden note\nwith more words --> finishes here.\n",
        "Intro <!-- hidden\nnote with more words --> finishes here.\n",
    ),
    (
        "<!--\nFirst hidden sentence. Keep this long line as it was.\n-->\n",
        "<!--\nFirst hidden sentence. Keep this long\nline as it was.\n-->\n",
    ),
])
def test_html_comment_alignment_preserves_boundaries(reference, current):
    results = align_line_breaks(reference, current, width=79)
    for result in reversed(results):
        current = (
            current[:result["start"]] + result["aligned"]
            + current[result["stop"]:]
        )
    assert current == reference


def test_html_comment_hunk_keeps_context_during_prose_lint():
    reference = (
        "<!-- unchanged opening\n"
        "Hidden sentence. This long commented line must remain intact.\n"
        "-->\nVisible sentence.\nNext visible sentence.\n"
    )
    current = reference.replace("-->\nVisible", "--> Visible").replace(
        "Visible sentence.\nNext", "Visible sentence. Next"
    )
    results = align_line_breaks(reference, current, width=30)
    for result in reversed(results):
        current = (
            current[:result["start"]] + result["aligned"]
            + current[result["stop"]:]
        )
    assert current == reference


def test_visible_sentence_fix_ignores_comment_sentence_boundary():
    reference = "Intro <!-- Hidden sentence. Stay here. --> first draft.\n"
    current = (
        "Intro <!-- Hidden sentence. Stay here. --> visible sentence. "
        "Next sentence.\n"
    )
    results = align_line_breaks(reference, current, width=79)
    (result,) = results
    assert result["aligned"] == (
        "Intro <!-- Hidden sentence. Stay here. --> visible sentence.\n"
        "Next sentence.\n"
    )


def test_literal_comment_in_fenced_code_does_not_enable_alignment():
    reference = "```html\n<!-- Hidden words on one line. -->\n```\n"
    current = "```html\n<!-- Hidden words\non one line. -->\n```\n"
    assert all(
        result["aligned"] == result["before"]
        for result in align_line_breaks(reference, current, width=20)
    )


def test_comment_alignment_preserves_reference_whitespace():
    reference = "<!--\nFirst\tstable words \ncontinued here.\n-->\n"
    current = "<!--\nFirst stable\nwords continued here.\n-->\n"
    (result,) = align_line_breaks(reference, current, width=20)
    restored = (
        current[:result["start"]] + result["aligned"]
        + current[result["stop"]:]
    )
    assert restored == reference


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
@pytest.mark.parametrize("body", [
    r"$$R_c \approx (100\,\text{nm·K})/\Delta T$$",
    r"$$R_c \approx 100/28 \approx 3.6\,\text{nm}$$",
    "Attached(punctuation),without spaces.",
])
def test_hidden_source_layout_matches_across_attached_punctuation(
    tmp_path, body, ending,
):
    import subprocess

    reference = (
        "Visible prose.\n<!--\nRS: Calculation:\n" + body + "\n-->\n"
        "Visible $x$ (reference): preserve this space.\n"
    ).replace("\n", ending)
    changed_body = body.replace("$$", "$$\n", 1)
    if body.endswith("$$"):
        changed_body = changed_body[:-2] + "\n$$"
    else:
        changed_body = body.replace("(", " ( ").replace(
            "),", " ) ,\n"
        )
    current = reference.replace(body, changed_body.replace("\n", ending))
    restored = current
    for result in reversed(align_line_breaks(reference, current, width=79)):
        restored = (
            restored[:result["start"]] + result["aligned"]
            + restored[result["stop"]:]
        )
    assert restored == reference
    old, new = tmp_path / "old.md", tmp_path / "new.md"
    old.write_bytes(reference.encode())
    new.write_bytes(current.encode())
    run([str(old), str(new)])
    # wmatch aligns hidden source to the reference (CPB, below, keeps the
    # working copy's comment layout).
    assert new.read_bytes() == reference.encode()
    subprocess.run(["git", "init", str(tmp_path)], check=True,
                   capture_output=True)
    new.write_bytes(reference.encode())
    subprocess.run(["git", "-C", str(tmp_path), "add", "new.md"],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name",
                    "Test"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.email",
                    "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "Base"],
                   check=True, capture_output=True)
    subprocess.run(["git", "-C", str(tmp_path), "tag", "jf_last"],
                   check=True)
    new.write_bytes(current.encode())
    autofix_markdown_file(new, wrapnumber=79, git_ref="jf_last")
    assert new.read_bytes() == current.encode()
    assert not autofix_markdown_file(
        new, wrapnumber=79, git_ref="jf_last",
    )["fixes"]


def test_literal_comment_delimiters_remain_opaque():
    delimiter = "`"
    reference = f"Use {delimiter}<!-- hidden words -->{delimiter} here.\n"
    current = f"Use {delimiter}<!--hidden words-->{delimiter} here.\n"
    assert all(
        result["aligned"] == result["before"]
        for result in align_line_breaks(reference, current, width=79)
    )


@pytest.mark.parametrize("reference,current", [
    (
        r"$$\tau_c= \frac{4\pi\eta r^3}{3 k_B T}$${#eq:SDE}" + "\n",
        "$$\n" + r"\tau_c= \frac{4\pi\eta r^3}{3 k_B T}"
        + "\n$${#eq:SDE}\n",
    ),
    ("$$a + b$$\n", "$$\na +\nb\n$$\n"),
    ("$$\n x = y\n$$\n", "$$\n\t  x = y\n$$\n"),
    ("$$a + " + "b + " * 30 + "c$$\n",
     "$$\na + " + "b + " * 30 + "c\n$$\n"),
    (r"$$r(w_0) = \begin{cases}" + "\n"
     + r"m w_0 + \delta & w_0 < 20 \\[8pt]" + "\n"
     + r"c & w_0 \geq 20\end{cases}$$" + "\n",
     "$$\n" + r"r(w_0) = \begin{cases}" + "\n"
     + r"m w_0 + \delta & w_0 < 20 \\[8pt]" + "\n"
     + r"c & w_0 \geq 20\end{cases}" + "\n$$\n"),
])
def test_math_layout_restores_baseline_without_prose_lint(reference, current):
    for result in reversed(align_line_breaks(reference, current, width=79)):
        current = (
            current[:result["start"]] + result["aligned"]
            + current[result["stop"]:]
        )
    assert current == reference


def test_inline_math_changed_value_keeps_edit_and_restores_whitespace():
    reference = "$0.51\\ \\mathrm{mPa}\\cdot\\mathrm{s}$\n"
    current = "$0.506\\\n\\mathrm{mPa}\\cdot\\mathrm{s}$\n"
    (result,) = align_line_breaks(reference, current, width=79)
    assert result["aligned"] == reference.replace("0.51", "0.506")


def test_changed_first_word_still_restores_presentation_indentation():
    reference = "  Old wording stays here.\n"
    current = " New wording stays here.\n"
    (result,) = align_line_breaks(reference, current, width=79)
    assert result["aligned"] == "  New wording stays here.\n"


def test_equation_hunk_starts_inside_display_math():
    reference = "$$\n  a + b = c\n  + d\n$$\nVisible sentence.\n"
    current = reference.replace("  a + b = c\n  + d", "\ta + b = c + d")
    for result in reversed(align_line_breaks(reference, current, width=10)):
        current = (
            current[:result["start"]] + result["aligned"]
            + current[result["stop"]:]
        )
    assert current == reference


def test_many_hunks_do_not_reparse_the_whole_document(monkeypatch):
    reference = "".join(
        f"Paragraph {number} has stable reference words\n"
        "and continues on a second line.\n\n"
        for number in range(40)
    )
    current = reference.replace("words\nand", "words and")
    scanned = []
    original = wrap_sentences.markdown_syntax

    def record_scans(text, *args, **kwargs):
        scanned.append(len(text))
        return original(text, *args, **kwargs)

    monkeypatch.setattr(wrap_sentences, "markdown_syntax", record_scans)
    results = align_line_breaks(reference, current, width=79)
    assert len(results) == 40
    for result in reversed(results):
        current = (
            current[:result["start"]] + result["aligned"]
            + current[result["stop"]:]
        )
    assert current == reference
    # Parsing work stays proportional to document size as hunks accumulate.
    assert sum(scanned) < 20 * len(reference)


@pytest.mark.parametrize("block", [
    "  <!--\nHidden sentence. Stay here.\n\nHidden words\ncontinue.\n-->\n",
    "$$\na = b\n\n  + c\n  + d\n$$\n",
    "```\nLiteral code.\n\nMore literal code.\n```\n",
])
def test_bounded_context_preserves_blocks_with_blank_lines(block):
    reference = "Introductory paragraph.\n\n" + block + "\nFinal paragraph.\n"
    current = reference.replace("words\ncontinue", "words continue").replace(
        "  + c\n  + d", "  + c + d",
    )
    results = align_line_breaks(reference, current, width=25)
    for result in reversed(results):
        current = (
            current[:result["start"]] + result["aligned"]
            + current[result["stop"]:]
        )
    assert current == reference


@pytest.mark.parametrize("text", [
    "```tex\n$$x + y$$\n```\n",
    "    $$x + y$$\n",
    "Use `$$x + y$$` as literal code.\n",
    r"An escaped \$ is ordinary text." + "\n",
])
def test_literal_math_markers_do_not_enable_alignment(text):
    current = text.replace("x + y", "x  + y")
    assert all(
        result["aligned"] == result["before"]
        for result in align_line_breaks(text, current, width=79)
    )


def test_batched_word_diff_keeps_hunks_isolated(monkeypatch):
    reference = (
        "Former introduction\nsame reference words\nformer closing.\n"
        "\nUnchanged anchor.\n\n"
        "Other introduction\nsame reference words\nother closing.\n"
    )
    current = (
        "Changed words in introduction same reference words "
        "changed words in closing.\n"
        "\nUnchanged anchor.\n\n"
        "Updated words in introduction same reference words "
        "updated words in closing.\n"
    )
    expected = [
        "Changed words in introduction\nsame reference words\n"
        "changed words in closing.\n",
        "Updated words in introduction\nsame reference words\n"
        "updated words in closing.\n",
    ]
    calls = []
    original_run = line_alignment.subprocess.run

    def record_diff(command, **options):
        calls.append(Path(command[-1]).read_text())
        return original_run(command, **options)

    monkeypatch.setattr(line_alignment.subprocess, "run", record_diff)
    results = align_line_breaks(reference, current)
    assert [result["aligned"] for result in results] == expected
    # Initial line diff, batched word diff, then batched restored-line diff.
    assert len(calls) == 3


def test_short_line_rejoins_the_reference_line_it_had_in_the_edit():
    reference = (
        "Former introduction\nstable reference words\nformer closing.\n"
    )
    current = "X stable reference words rewritten closing.\n"
    (result,) = align_line_breaks(reference, current)
    # "X" was joined to the reference words in the edit, and the joined
    # line fits; "rewritten closing." may not join that line a second time
    assert result["aligned"] == (
        "X stable reference words\nrewritten closing.\n"
    )


@pytest.mark.parametrize("comma", ["", ","])
@pytest.mark.parametrize("location", ["elsewhere", "same_hunk"])
def test_repeated_short_line_does_not_exempt_an_inserted_fragment(
    comma, location,
):
    citation = "(@fig:TEMPOOH_vs_TEMPOSO4(b))"
    if location == "elsewhere":
        old_prefix = new_prefix = "which\n\nUnchanged anchor.\n\n"
    else:
        old_prefix = "which\noriginal opening words\n"
        new_prefix = "which changed opening words\n"
    reference = (
        old_prefix + citation + comma + "\nlikely arises from larger\n"
    )
    current = (
        new_prefix + citation + ",\nwhich likely arises from larger\n"
    )
    results = align_line_breaks(reference, current, width=55)
    for result in reversed(results):
        current = (
            current[:result["start"]] + result["aligned"]
            + current[result["stop"]:]
        )
    assert citation + ",\nwhich likely arises from larger\n" in current


def test_matched_short_line_can_still_be_restored():
    reference = (
        "Former opening has four words\nwhich\n"
        "following stable words remain here\n"
    )
    current = (
        "Changed opening has four words which "
        "following stable words remain here\n"
    )
    (result,) = align_line_breaks(reference, current)
    assert result["aligned"] == reference.replace("Former", "Changed")


@pytest.mark.parametrize("fragment,restore", [
    (r"$\alpha\beta\gamma$", False),
    ("link){#one two three four}", True),
])
def test_fragment_word_count_handles_math_and_attribute_tokens(
    fragment, restore,
):
    reference = "Former opening\nstable reference words\nformer closing.\n"
    current = (
        fragment
        + " stable reference words rewritten closing has four words.\n"
    )
    (result,) = align_line_breaks(reference, current)
    # the math is one word, so it is a short line that rejoins the
    # reference words it had in the edit; the attribute text is not short
    assert ("\nstable reference words\n" in result["aligned"]) == restore


@pytest.mark.parametrize("count", [1, 2, 3, 4])
@pytest.mark.parametrize("side", ["before", "after"])
def test_short_fragment_rejoins_reference_words_within_desired_width(
    count, side,
):
    reference = "Former opening\nstable reference words\nformer closing.\n"
    fragment = " ".join(["substantial"] * count)
    current = (
        fragment + " stable reference words with a rewritten closing.\n"
        if side == "before" else
        "Here is a rewritten opening stable reference words " + fragment
        + ".\n"
    )
    (result,) = align_line_breaks(reference, current)
    # A fragment of 1-3 words rejoins the reference words it had in the
    # edit when the joined line fits in desired_width (45); four words
    # are not a short line.
    joined = (
        fragment + " stable reference words" if side == "before"
        else "stable reference words " + fragment + "."
    )
    assert ("\nstable reference words\n" in result["aligned"]) == (
        count > 3 or len(joined) > 45
    )


@pytest.mark.parametrize("punctuation", [",", ";", ":", ")", "--", "–", "—"])
@pytest.mark.parametrize("distance", [0, 19, 20, 21])
def test_dependent_phrase_lint_applies_below_maximum_width(
    tmp_path,
    punctuation,
    distance,
):
    prefix = "These measurements characterize the dynamics" + punctuation
    width = len(prefix) + 20
    text = prefix + " short phrase.\n"
    assert len(text.rstrip()) < width
    issues = check_prose(text, width, distance)
    expected = prefix + "\nshort phrase.\n" if distance >= 20 else text
    assert bool(issues) == (distance >= 20)
    if issues:
        assert issues[0][1].startswith("trailing dependent phrase:")
    assert wrap_prose(text, width, distance) == expected
    path = tmp_path / "source.md"
    path.write_text(text)
    report = autofix_markdown_file(path, width, distance)
    assert path.read_text() == expected
    assert bool(report["fixes"]) == (distance >= 20)
    assert check_prose(expected, width, distance) == []


def test_dependent_phrase_can_break_before_an_open_parenthesis():
    prefix = "These measurements characterize the dynamics"
    text = prefix + " (a short phrase).\n"
    width = len(prefix) + 20
    assert wrap_prose(text, width) == prefix + "\n(a short phrase).\n"
    assert check_prose(text, width, 20)[0][1].startswith(
        "trailing dependent phrase:"
    )


def test_repeated_word_pair_width_fix_uses_the_reported_column(tmp_path):
    text = "Start " + "extra words " * 20 + "end.\n"
    path = tmp_path / "source.md"
    path.write_text(text)
    autofix_markdown_file(path, wrapnumber=79)
    assert path.read_text() == wrap_prose(text, 79)
    assert len(path.read_text().splitlines()[0]) > 60


@pytest.mark.parametrize("reference,current,expected", [
    (
        "rotational correlation time calculated from\n"
        "the feedback-guided temperature-dependent\n"
        "spectra of TEMPO-SO~4~ in isooctane\n"
        "for large RMs ($w_0=20$).\n",
        "rotational correlation time calculated from the\n"
        "spectral-feedback-guided VT spectra of\n"
        "TEMPO-SO~4~ in isooctane for large RMs\n"
        "($w_0=20$).\n",
        "rotational correlation time calculated from\n"
        "the spectral-feedback-guided VT\n"
        "spectra of TEMPO-SO~4~ in isooctane\n"
        "for large RMs ($w_0=20$).\n",
    ),
    (
        "These observations suggest that future\n"
        "feedback-guided experiments could use the\n"
        "rmsd cumulant to automate temperature control\n"
        "and detect continued spectral evolution that\n"
        "is not apparent from $\\tau_c$\nalone.\n",
        "These observations suggest that future\n"
        "spectral-feedback-guided VT experiments could\n"
        "use the rmsd cumulant to automate temperature\n"
        "control and detect continued spectral\n"
        "evolution that is not apparent from $\\tau_c$\nalone.\n",
        "These observations suggest that future\n"
        "spectral-feedback-guided VT experiments could use the\n"
        "rmsd cumulant to automate temperature control\n"
        "and detect continued spectral evolution that\n"
        "is not apparent from $\\tau_c$\nalone.\n",
    ),
])
def test_wmatch_finishes_restoration_before_guarding_screenshot_hunks(
    tmp_path, reference, current, expected,
):
    old, new = tmp_path / "old.md", tmp_path / "new.md"
    old.write_text(reference)
    new.write_text(current)
    for _ in range(2):
        run([str(old), str(new)])
        assert new.read_text() == expected


@pytest.mark.parametrize("reference,current", [
    (
        "These stable words explain the water near an interface.\n",
        "These stable words explain the water\nnear an interface.\n",
    ),
    (
        "First sentence. Second sentence stays on its reference line.\n",
        "First sentence. Second sentence stays\non its reference line.\n",
    ),
    (
        "Former opening\nstable reference words\nformer closing.\n",
        "X stable reference words rewritten closing.\n",
    ),
])
def test_wmatch_guards_only_lines_in_the_restored_diff(
    tmp_path, reference, current,
):
    old, new = tmp_path / "old.md", tmp_path / "new.md"
    old.write_text(reference)
    new.write_text(current)
    run([str(old), str(new)], wrapnumber=20, desired_width=20)
    if current.startswith("X "):
        # The restored middle line separates two edited hunks. Short-line
        # guards must not consume it to join either edited fragment.
        assert new.read_text() == (
            "X\nstable reference words\nrewritten closing.\n"
        )
    else:
        # Both width and sentence guards must leave restored lines alone.
        assert new.read_text() == reference


def test_wmatch_leaves_prose_linting_to_cpb(tmp_path):
    reference = (
        "First sentence. Second sentence.\n\nUnchanged anchor.\n\n"
        "Original words remain here.\n"
    )
    old, new = tmp_path / "old.md", tmp_path / "new.md"
    old.write_text(reference)
    new.write_text(reference.replace(
        "Original words remain here.", "First sentence. Second sentence.",
    ))
    run([str(old), str(new)], trailing_dependent_phrase=0)
    assert new.read_text() == reference.replace(
        "Original words remain here.", "First sentence. Second sentence.",
    )


@pytest.mark.parametrize("separator", ["\n", "  \n", "\\\n"])
def test_wmatch_leaves_short_line_joining_to_cpb(tmp_path, separator):
    old, new = tmp_path / "old.md", tmp_path / "new.md"
    old.write_text(
        "Former opening words here.\nOriginal ending words continue here.\n"
    )
    new.write_text("X" + separator + "Changed ending words continue here.\n")
    run([str(old), str(new)], trailing_dependent_phrase=0)
    assert new.read_text() == (
        "X" + separator + "Changed ending words continue here.\n"
    )


def test_short_line_restored_from_reference_is_not_rejoined():
    # from a manuscript: only the math changed, and the reference put
    # "of" on the math line; joining "of $...$" back onto the restored
    # line above would add that line to the diff
    reference = (
        "the experimentally observed rotational correlation time\n"
        "of $\\tau_c=1.23\\;\\text{ns}$\n"
        "reported in @fig:IsoTSO4TempCycle (blue).\n"
    )
    current = (
        "the experimentally observed rotational correlation time of\n"
        "$\\tau_c=10^{-9.046}\\;\\text{s}=900.\\;\\text{ps}$\n"
        "reported in @fig:IsoTSO4TempCycle (blue).\n"
    )
    (result,) = align_line_breaks(
        reference, current, width=79, desired_width=45, punctuation_slop=20,
    )
    assert result["aligned"] == (
        "the experimentally observed rotational correlation time\n"
        "of $\\tau_c=10^{-9.046}\\;\\text{s}=900.\\;\\text{ps}$\n"
    )


@pytest.mark.parametrize("preserve", [False, True])
def test_inserted_word_stays_with_the_line_it_was_joined_to(preserve):
    # restoring the reference line strands "and"; it was joined to that
    # line in the edit, and the joined line fits, so it rejoins (cpb and
    # wmatch alike)
    reference = "this is a line\nthis is another line\n"
    current = "this is a line\nand this is another line\n"
    (result,) = align_line_breaks(
        reference, current, width=79, desired_width=45,
        preserve_reference_lines=preserve,
    )
    assert result["aligned"] == "and this is another line\n"


ISOLATED_THE_REFERENCE = (
    "equilibrium.\n"
    "(Any heat generated from an unstable embryo\n"
    "formation would be quickly used up as the\n"
    "embryo falls apart.)\n"
)
ISOLATED_THE_CURRENT = (
    "equilibrium.\n"
    "(If formation of a transient embryo generates heat,\n"
    "the dissolution of another transient embryo absorbs the heat.)\n"
)


def test_isolated_title_lowercase_word_is_not_an_anchor_word():
    # "the" ends a reference line, and survives a rewrite of the sentence,
    # but neither of its neighbours is an anchor word, so it must not drag
    # the reference line break back in after it.
    restored = ISOLATED_THE_CURRENT
    for result in reversed(align_line_breaks(
        ISOLATED_THE_REFERENCE, ISOLATED_THE_CURRENT, width=79,
        alignment_only=True, keep_comment_layout=True,
    )):
        restored = (
            restored[:result["start"]] + result["aligned"]
            + restored[result["stop"]:]
        )
    assert "heat,\nthe dissolution" in restored


def test_cpb_does_not_restore_reference_break_after_isolated_the(tmp_path):
    # Without an anchor word at "the", the reference line break no longer
    # returns after it; the optional wrap toward the desired width decides.
    import subprocess

    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True,
                       capture_output=True)

    source = tmp_path / "content.md"
    git("init")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.com")
    source.write_text(ISOLATED_THE_REFERENCE)
    git("add", "content.md")
    git("commit", "-m", "Base")
    git("tag", "jf_last")
    source.write_text(ISOLATED_THE_CURRENT)
    autofix_markdown_file(source, wrapnumber=79, git_ref="jf_last")
    assert source.read_text() == (
        "equilibrium.\n"
        "(If formation of a transient embryo generates\n"
        "heat, the dissolution of another transient\n"
        "embryo absorbs the heat.)\n"
    )
