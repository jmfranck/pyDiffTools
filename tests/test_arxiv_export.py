import os
from pathlib import Path
import shutil
import tarfile

import pytest

from pydifftools.arxiv_export import canonical_supplement_heading
from pydifftools.command_line import main


@pytest.mark.skipif(not shutil.which("pandoc"), reason="requires Pandoc")
@pytest.mark.parametrize("heading", [
    "# Supporting Information",
    "## **Supporting info.** {#appendix}",
    "Supplementary Materials\n=======================",
])
def test_canonical_supplement_heading(heading):
    before = "# Main\n\n```md\n# Supporting info\n```\n\n"
    after = "\n\n## Supplementary result\n\nReference @Fig:main.\n"
    assert canonical_supplement_heading(before + heading + after) == (
        before + "# Supporting Information" + after
    )


@pytest.mark.skipif(not shutil.which("pandoc"), reason="requires Pandoc")
def test_arxiv_build_preserves_the_master(tmp_path, monkeypatch):
    project = tmp_path / "my.paper"
    project.mkdir()
    monkeypatch.chdir(project)
    markdown = "# Main\n\nText.\n\n# Supporting info\n\nAppendix.\n"
    Path("content.md").write_text(markdown)
    master = r"\RequirePackage{snapshot}" + "\n% This master is user-owned.\n"
    Path("main.tex").write_text(master)
    Path("main.aux").write_text("stale auxiliary state\n")
    Path("build_pdf.sh").write_text(
        "set -eu\n"
        'test "$1" = --separate\n'
        "test ! -e main.aux\n"
        "grep -q '^# Supporting Information$' content.md\n"
        "printf 'main body\\n' > content.tex\n"
        "printf 'supplement body\\n' > supp_content.tex\n"
        "printf '*{file}{content.tex}\\n*{file}{supp_content.tex}\\n'"
        " > main.dep\n"
        "touch main.pdf paper.pdf suppinfo.pdf\n"
    )
    main(["arxiv", "main.tex", "--separate"])
    assert Path("content.md").read_text() == markdown
    assert Path("main.tex").read_text() == master
    assert not Path("supp_content.tex").exists()
    name = "my.paper_forarxiv"
    with tarfile.open(project / (name + ".tgz")) as archive:
        expected = {
            "main.tex": master, "content.tex": "main body\n",
            "supp_content.tex": "supplement body\n",
        }
        for filename, content in expected.items():
            member = archive.extractfile(f"{name}/{filename}")
            assert member.read().decode() == content
        assert f"{name}/main.aux" not in archive.getnames()
    assert (project / (name + ".pdf")).is_file()
    separate = project / (name + "-separate")
    assert {path.name for path in separate.iterdir()} == {
        "paper.pdf", "suppinfo.pdf",
    }


def test_arxiv_packages_a_prebuilt_tex_master(tmp_path, monkeypatch):
    project = tmp_path / "existing"
    project.mkdir()
    monkeypatch.chdir(project)
    Path("test.tex").write_text(r"\RequirePackage{snapshot}")
    Path("test.dep").write_text(
        "*{file}{body}\n*{package}{local}\n*{file}{test.bbl}\n"
        "*{file}{references.bib}\n*{file}{new.bst}\n"
    )
    Path("test.bbl").write_text("% Compiled bibliography\n")
    Path("references.bib").write_text("% Raw bibliography\n")
    Path("new.bst").write_text("% Bibliography style\n")
    Path("body.tex").write_text("Main body\n")
    Path("local.sty").write_text("% Local style\n")
    main(["arxiv", "test.tex"])
    with tarfile.open(project / "existing_forarxiv.tgz") as archive:
        assert set(archive.getnames()) == {
            "existing_forarxiv", "existing_forarxiv/ms.tex",
            "existing_forarxiv/body.tex", "existing_forarxiv/local.sty",
            "existing_forarxiv/ms.bbl",
        }


@pytest.mark.skipif(not shutil.which("pandoc"), reason="requires Pandoc")
def test_arxiv_converts_svg_figures_with_inkscape(tmp_path, monkeypatch):
    project = tmp_path / "svg.paper"
    (project / "Figures").mkdir(parents=True)
    tools = tmp_path / "bin"
    tools.mkdir()
    # Record each call, then write the PDF named by --export-filename.
    (tools / "inkscape").write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >> {tmp_path / 'inkscape.log'}\n"
        'printf "pdf from %s\\n" "$1" > "${2#--export-filename=}"\n'
    )
    (tools / "inkscape").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    monkeypatch.chdir(project)
    markdown = (
        "# Main\n\n![Scheme](Figures/scheme.svg){#fig:scheme width=3in}\n\n"
        "```md\n![Example](Figures/example.svg)\n```\n\n"
        "# Supporting info\n\nAppendix.\n"
    )
    Path("content.md").write_text(markdown)
    Path("Figures/scheme.svg").write_text("<svg/>\n")
    Path("main.tex").write_text(r"\RequirePackage{snapshot}" + "\n")
    Path("build_pdf.sh").write_text(
        "set -eu\n"
        "grep -q '](Figures/scheme.pdf)' content.md\n"
        "grep -q '](Figures/example.svg)' content.md\n"
        "printf '*{file}{Figures/scheme.pdf}\\n' > main.dep\n"
        "touch main.pdf\n"
    )
    main(["arxiv", "main.tex"])
    assert Path("content.md").read_text() == markdown
    assert not Path("Figures/scheme.pdf").exists()
    log = (tmp_path / "inkscape.log").read_text().splitlines()
    assert len(log) == 1 and log[0].endswith("Figures/scheme.pdf")
    name = "svg.paper_forarxiv"
    with tarfile.open(project / (name + ".tgz")) as archive:
        assert set(archive.getnames()) == {
            name, f"{name}/Figures", f"{name}/Figures/scheme.pdf",
            f"{name}/main.tex",
        }
        member = archive.extractfile(f"{name}/Figures/scheme.pdf")
        assert member.read().decode().startswith("pdf from ")
