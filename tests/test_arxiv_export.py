import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import zipfile

import pytest

from pydifftools.arxiv_export import TEMPLATE, canonical_supplement_heading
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


@pytest.fixture(scope="module")
def texlive():
    if not all(shutil.which(tool) for tool in ("pandoc", "pandoc-crossref")):
        pytest.skip("requires Pandoc and pandoc-crossref")
    env = os.environ.copy()
    if not shutil.which("pdflatex"):
        candidates = sorted(Path.home().glob(
            ".local/texlive/*/bin/*/pdflatex",
        ), reverse=True)
        if candidates:
            env["PATH"] = os.pathsep.join((str(candidates[0].parent),
                                          env["PATH"]))
    for tool in ("pdflatex", "bibtex", "kpsewhich"):
        if not shutil.which(tool, path=env["PATH"]):
            pytest.skip(f"requires {tool}")
    for package in ("revtex4-2.cls", "bibunits.sty", "glossaries.sty",
                    "snapshot.sty", "blindtext.sty", "datetime.sty",
                    "textcase.sty", "lmodern.sty"):
        if subprocess.run(["kpsewhich", package], env=env,
                          capture_output=True).returncode:
            pytest.skip(f"requires {package}")
    return env


@pytest.fixture(scope="module")
def combined_submission(tmp_path_factory, texlive):
    project = tmp_path_factory.mktemp("standalone_arxiv")
    draft = project / "content.md"
    draft.write_text(
        "---\n"
        "title: A Switchable Manuscript\n"
        "author: Example Author\n"
        "bibliography: library.bib\n"
        "---\n\n"
        "# Paper methods {#sec:paper}\n\n"
        "Primary result [@paperref]. See @sec:supplement.\n\n"
        "# Supplementary Materials\n\n"
        "# Supplement methods {#sec:supplement}\n\n"
        "Secondary result [@suppref]. See @sec:paper.\n",
        encoding="utf-8",
    )
    (project / "library.bib").write_text(
        "@article{paperref, author={A. First}, title={Primary source},\n"
        "  journal={Example}, year={2020}, volume={1}, pages={1--2}}\n"
        "@article{suppref, author={B. Second}, title={Secondary source},\n"
        "  journal={Example}, year={2021}, volume={2}, pages={3--4}}\n",
        encoding="utf-8",
    )
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.chdir(project.parent)
        monkeypatch.setenv("PATH", texlive["PATH"])
        main(["arxiv", str(draft)])
    assert not (project / "ms.tex").exists()
    return project / (project.name + "_forarxiv")


def test_arxiv_builds_and_packages_combined_revtex(
    tmp_path, combined_submission, texlive,
):
    assert combined_submission.with_suffix(".pdf").read_bytes()[:5] == b"%PDF-"
    with zipfile.ZipFile(combined_submission.with_suffix(".zip")) as archive:
        assert archive.read("ms.tex") == (TEMPLATE / "ms.tex").read_bytes()
        assert not any(name.endswith((".bib", ".bst"))
                       for name in archive.namelist())
        bibliography = archive.read("ms.bbl")
        assert b"\\ifcase\\arxivbibunit" in bibliography
        assert b"{paperref}" in bibliography
        assert b"{suppref}" in bibliography
        archive.extractall(tmp_path)
    for _ in range(3):
        subprocess.run(
            ["pdflatex", "-halt-on-error", "-interaction=nonstopmode",
             "-no-shell-escape", "ms.tex"],
            cwd=tmp_path, env=texlive, stdout=subprocess.PIPE, check=True,
        )
    aux = (tmp_path / "ms.aux").read_text()
    assert r"\newlabel{sec:paper}{{I}" in aux
    assert r"\newlabel{sec:supplement}{{S1}" in aux
    log = (tmp_path / "ms.log").read_text(errors="replace")
    assert "undefined" not in "\n".join(
        line for line in log.splitlines() if "Warning:" in line
    )


def test_arxiv_master_can_be_switched_manually(
    tmp_path, combined_submission, texlive,
):
    with zipfile.ZipFile(combined_submission.with_suffix(".zip")) as archive:
        archive.extractall(tmp_path)
    shutil.copy2(combined_submission.parent / "library.bib",
                 tmp_path / "references.bib")
    shutil.copy2(TEMPLATE / "new.bst", tmp_path)
    original = (tmp_path / "ms.tex").read_text()
    jobs = {
        "paper": ("Paper", "paperref"),
        "suppinfo": ("Supplement", "suppref"),
    }

    def compile_job(job, *flags):
        subprocess.run(
            ["pdflatex", "-halt-on-error", "-interaction=nonstopmode",
             "-no-shell-escape", *flags, job + ".tex"],
            cwd=tmp_path, env=texlive, stdout=subprocess.PIPE, check=True,
        )

    for job, (switch, citation) in jobs.items():
        (tmp_path / (job + ".tex")).write_text(
            rf"\def\RMESRSeparate{switch}{{}}" + "\n" + original,
        )
        compile_job(job, "-draftmode")
        subprocess.run(["bibtex", job + "-bu1"], cwd=tmp_path, env=texlive,
                       stdout=subprocess.PIPE, check=True)
        bibliography = (tmp_path / (job + "-bu1.bbl")).read_text()
        assert "{" + citation + "}" in bibliography
        assert bibliography.count(r"\bibitem") == 1
    for _ in range(3):
        for job in jobs:
            compile_job(job)
    for job in jobs:
        assert (tmp_path / (job + ".pdf")).read_bytes()[:5] == b"%PDF-"
        log = (tmp_path / (job + ".log")).read_text(errors="replace")
        assert "undefined" not in "\n".join(
            line for line in log.splitlines() if "Warning:" in line
        )
    assert r"\newlabel{sec:paper}{{I}" in (tmp_path / "paper.aux").read_text()
    assert r"\newlabel{sec:supplement}{{S1}" in (
        tmp_path / "suppinfo.aux"
    ).read_text()


def test_arxiv_packages_sources_when_a_tex_package_is_missing(
    tmp_path, monkeypatch, capsys, texlive,
):
    project = tmp_path / "missing-package"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("PATH", texlive["PATH"])
    Path("content.md").write_text("# Paper\n\nText.\n")
    master = "\\RequirePackage{pydifft-missing-test-package}\n" + (
        TEMPLATE / "ms.tex"
    ).read_text()
    Path("ms.tex").write_text(master)
    # This catches any regression that hands the build to the project.
    Path("build_pdf.sh").write_text("exit 99\n")
    main(["arxiv"])
    output = project / "missing-package_forarxiv"
    with zipfile.ZipFile(output.with_suffix(".zip")) as archive:
        assert archive.read("ms.tex").decode() == master
        assert b"Text." in archive.read("content.tex")
    assert not output.with_suffix(".pdf").exists()
    assert "texliveonfly ms.tex" in capsys.readouterr().err


@pytest.mark.skipif(
    not all(shutil.which(tool) for tool in ("pandoc", "pandoc-crossref")),
    reason="requires Pandoc and pandoc-crossref",
)
def test_arxiv_converts_svg_image_nodes(tmp_path, monkeypatch):
    project = tmp_path / "svg.paper"
    (project / "Figures").mkdir(parents=True)
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "inkscape").write_text(
        "#!/bin/sh\n"
        'printf "pdf from %s\\n" "$1" > "${2#--export-filename=}"\n'
    )
    (tools / "pdflatex").write_text(
        "#!/bin/sh\n"
        "printf '! LaTeX Error: File %s not found.\\n' \"'revtex4-2.cls'\"\n"
        "exit 1\n"
    )
    for tool in tools.iterdir():
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    monkeypatch.chdir(project)
    Path("Figures/scheme.svg").write_text("<svg/>\n")
    Path("draft.md").write_text(
        "# Main\n\n![Scheme](Figures/scheme.svg){#fig:scheme width=3in}\n\n"
        "Reference @fig:scheme.\n\n"
        "```md\n![Example](Figures/example.svg)\n```\n"
    )
    main(["arxiv", "draft.md"])
    with zipfile.ZipFile(project / "svg.paper_forarxiv.zip") as archive:
        assert archive.read("Figures/scheme.pdf").startswith(b"pdf from ")
        body = archive.read("content.tex")
        assert b"{Figures/scheme.pdf}" in body
        assert b"Figures/example.svg" in body
        assert rb"\label{fig:scheme}" in body
    assert not Path("Figures/scheme.pdf").exists()
