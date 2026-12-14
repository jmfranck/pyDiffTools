import json
import shutil

from lxml import html
import pytest

from pydifftools.acronyms import expand_acronyms, load_acronyms
from pydifftools.continuous import run_pandoc


@pytest.mark.parametrize("plural_first", [False, True])
def test_cpb_expands_first_acronym_and_keeps_source_map(
    tmp_path, plural_first,
):
    if not shutil.which("pandoc") or not shutil.which("pandoc-crossref"):
        pytest.skip("pandoc and pandoc-crossref are required")
    (tmp_path / "acronyms.yaml").write_text(
        "acronyms:\n  rm: {short: RM, long: Reverse Micelle}\n"
        "  te: {short: TE, long: Transverse Electric}\n"
    )
    first, later = ("RMs", "RM") if plural_first else ("RM", "RMs")
    source = tmp_path / "notes.md"
    original = (
        "---\nacronyms-file: acronyms.yaml\n---\n\n"
        "# RM\n\n"
        "`RM` and [RM](https://example.org) and XRMs and TE~102~.\n\n"
        f"{first} appear in the sample\n"
        f"and {later} persist after the change.\n"
    )
    source.write_text(original)
    target = tmp_path / "notes.html"
    run_pandoc(str(source), str(target), wrapnumber=100)
    page = html.parse(target)
    long = "Reverse Micelles" if plural_first else "Reverse Micelle"
    paragraph = page.xpath("//p")[1].text_content()
    assert paragraph == (
        f"{first} ({long}) appear in the sample "
        f"and {later} persist after the change."
    )
    assert "Transverse Electric" not in target.read_text()
    assert not page.xpath("//abbr")
    entries = json.loads(page.xpath('//*[@id="pydifft-line-map"]')[0].text)
    assert [points for _, path, points in entries
            if path == str(source) and points[0][1] == 9] == [
        [[0, 9], [paragraph.index("and"), 10]],
    ]
    assert source.read_text() == original


def test_cpb_preserves_existing_definitions_and_skips_nonprose():
    page = (
        "<html><body><h1>RM</h1><nav>RM</nav>"
        '<p><code>RM</code><span class="citation">RM</span></p>'
        '<div class="comment-overlay">RM</div>'
        '<div class="abstract">MB (Magnetic Bead) and Reverse Micelles (RMs).'
        "</div><p>RM and MB and TE"
        "<math><annotation>_{102}</annotation></math>."
        '</p><div id="refs">RM and TE</div></body></html>'
    )
    assert expand_acronyms(page, {
        "MB": ("mb", "Magnetic Bead"),
        "RM": ("rm", "Reverse Micelle"),
        "RMs": ("rm", "Reverse Micelles"),
        "TE": ("te", "Transverse Electric"),
    }, "LINENO") == page


def test_cpb_expands_first_use_in_abstract():
    page = expand_acronyms(
        '<html><body><div class="abstract">RMs occur.</div>'
        "<p>RM returns.</p></body></html>",
        {"RMs": ("rm", "Reverse Micelles"), "RM": ("rm", "Reverse Micelle")},
        "LINENO",
    )
    assert "RMs (Reverse Micelles) occur." in page
    assert "RM returns." in page


def test_cpb_glossary_opt_in_and_validation(tmp_path):
    glossary = tmp_path / "acronyms.yaml"
    glossary.write_text("acronyms: {rm: {short: RM}}\n")
    assert load_acronyms({}, tmp_path) == {}
    with pytest.raises(ValueError, match="rm.*needs short and long"):
        load_acronyms({"acronyms-file": glossary.name}, tmp_path)
    with pytest.raises(ValueError, match="Cannot read.*missing.yaml"):
        load_acronyms({"acronyms-file": "missing.yaml"}, tmp_path)
