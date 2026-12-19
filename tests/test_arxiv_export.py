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
    with tarfile.open(tmp_path / (name + ".tgz")) as archive:
        expected = {
            "main.tex": master, "content.tex": "main body\n",
            "supp_content.tex": "supplement body\n",
        }
        for filename, content in expected.items():
            member = archive.extractfile(f"{name}/{filename}")
            assert member.read().decode() == content
        assert f"{name}/main.aux" not in archive.getnames()
    assert (tmp_path / (name + ".pdf")).is_file()
    separate = tmp_path / (name + "-separate")
    assert {path.name for path in separate.iterdir()} == {
        "paper.pdf", "suppinfo.pdf",
    }


def test_arxiv_packages_a_prebuilt_tex_master(tmp_path, monkeypatch):
    project = tmp_path / "existing"
    project.mkdir()
    monkeypatch.chdir(project)
    Path("test.tex").write_text(r"\RequirePackage{snapshot}")
    Path("test.dep").write_text("*{file}{body}\n*{package}{local}\n")
    Path("body.tex").write_text("Main body\n")
    Path("local.sty").write_text("% Local style\n")
    main(["arxiv", "test.tex"])
    with tarfile.open(tmp_path / "existing_forarxiv.tgz") as archive:
        assert set(archive.getnames()) == {
            "existing_forarxiv", "existing_forarxiv/ms.tex",
            "existing_forarxiv/body.tex", "existing_forarxiv/local.sty",
        }
