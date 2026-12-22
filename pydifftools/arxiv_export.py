"""Stage Markdown manuscript builds without rewriting their TeX masters."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import zipfile

from .command_registry import register_command
from .copy_files import copy_image_files


# also used by: tests/test_arxiv_export.py to verify real Pandoc headings.
def canonical_supplement_heading(text):
    """Normalize the Markdown section heading expected by the build drivers."""
    # Pandoc's source positions distinguish real headings from examples in
    # fenced blocks. Only the matching heading's source lines are replaced.
    blocks = json.loads(subprocess.run(
        ["pandoc", "--from=commonmark_x+sourcepos", "--to=json"],
        input=text, text=True, stdout=subprocess.PIPE, check=True,
    ).stdout)["blocks"]

    def heading_text(value):
        if isinstance(value, list):
            return "".join(map(heading_text, value))
        if not isinstance(value, dict):
            return ""
        if value["t"] == "Str":
            return value["c"]
        if value["t"] in ("Space", "SoftBreak", "LineBreak"):
            return " "
        return heading_text(value.get("c"))

    headings = []
    for block in blocks:
        if block["t"] != "Header":
            continue
        level, attrs, title = block["c"]
        if re.fullmatch(
            r"(?:supporting|supplement(?:al|ary)?)[\s-]+"
            r"(?:info(?:rmation)?\.?|materials?|data)"
            r"(?:\s+for\b.+|\s*[:–—]\s*.*)?|supplement",
            heading_text(title).strip(), re.IGNORECASE,
        ):
            headings.append((level, dict(attrs[2])["data-pos"]))
    if not headings:
        raise ValueError("Could not find a Supporting Information heading")
    level = min(level for level, _ in headings)
    candidates = [span for rank, span in headings if rank == level]
    if len(candidates) != 1:
        raise ValueError("Found multiple Supporting Information headings")
    # Setext headings may report separate source spans for text and underline.
    spans = re.findall(r"(\d+):\d+-(\d+):(\d+)", candidates[0])
    start = min(int(first) for first, _, _ in spans) - 1
    stop = max(int(last) - (column == "1") for _, last, column in spans)
    lines = text.splitlines(keepends=True)
    ending = "\r\n" if lines[stop - 1].endswith("\r\n") else "\n"
    lines[start:stop] = ["# Supporting Information" + ending]
    return "".join(lines)


@register_command(
    "build and package manuscript sources for arXiv",
    help={"master": "Master TeX file", "separate": "Also build two PDFs",
          "source": "Markdown draft (default: content.md beside the driver)"},
    filename_extensions={"master": ".tex", "source": ".md"},
)
def arxiv(master, separate=False, source=None):
    master = Path(master)
    if not master.suffix:
        master = master.with_suffix(".tex")
    if not master.exists() and master.name == "main.tex":
        if (master.parent / "build_arxiv.sh").is_file():
            master = master.parent / "arxiv" / master.name
    master = master.resolve(strict=True)
    project = master.parent
    driver = project / "build_pdf.sh"
    zip_driver = master.parent.name == "arxiv" and (
        master.parent.parent / "build_arxiv.sh"
    ).is_file() and master.name == "main.tex"
    if zip_driver:
        project = master.parent.parent
        driver = project / "build_arxiv.sh"
    explicit_source = source is not None
    source = (
        Path(source).resolve(strict=True) if source else project / "content.md"
    )
    build = driver.is_file() and source.is_file()
    if (separate or explicit_source) and not build:
        raise ValueError("--separate and --source need a Markdown driver")
    name = project.name + "_forarxiv"
    output = project / name

    with tempfile.TemporaryDirectory(prefix="pydifft-arxiv-") as tmp:
        temporary = Path(tmp)
        submission = temporary / name
        if build:
            # {{{ stage the source tree and use the project's tested flags
            # Ignore generated TeX state, especially old bibliography and xr
            # files. The master and all build inputs are read from the copy.
            draft = source.read_text(encoding="utf-8")
            if re.search(r"^<{7} .+\n", draft, re.M):
                raise ValueError(f"Resolve merge conflicts in {source} first")
            draft = canonical_supplement_heading(draft)
            work = temporary / "work"
            shutil.copytree(project, work, ignore=shutil.ignore_patterns(
                ".*", "__pycache__", "*-separate", "pdf-figures",
                name, name + ".pdf",
                "*.aux", "*.bbl", "*.blg", "*.dep", "*.fls", "*.log", "*.out",
                "*.pdf.orig", "*.zip", "*.tgz", "*.mp4", "*.h5", "*.hdf5",
            ))
            # {{{ convert SVG figures to PDF, since pdfLaTeX cannot read SVG
            # Pandoc finds the real image references, so SVG paths inside
            # code blocks or ordinary links are left alone.
            pending = [json.loads(subprocess.run(
                ["pandoc", "--from=commonmark_x", "--to=json"],
                input=draft, text=True, stdout=subprocess.PIPE, check=True,
            ).stdout)["blocks"]]
            svg_figures = set()
            while pending:
                value = pending.pop()
                if isinstance(value, list):
                    pending.extend(value)
                elif isinstance(value, dict):
                    if (value.get("t") == "Image"
                            and value["c"][2][0].lower().endswith(".svg")):
                        svg_figures.add(value["c"][2][0])
                    pending.append(value.get("c"))
            if svg_figures and shutil.which("inkscape") is None:
                raise RuntimeError("Inkscape is needed to convert SVG figures")
            for figure in sorted(svg_figures):
                svg = work / figure
                if not svg.is_file():
                    raise ValueError(f"Could not find SVG figure {figure}")
                subprocess.run([
                    "inkscape", str(svg),
                    "--export-filename=" + str(svg.with_suffix(".pdf")),
                ], check=True)
                draft, count = re.subn(
                    r"(?<=[(<\s])" + re.escape(figure) + r"(?=[)>\s])",
                    lambda match: figure[:-4] + ".pdf", draft,
                )
                if not count:
                    raise ValueError(f"Could not rewrite the path {figure}")
            # }}}
            (work / "content.md").write_text(draft, encoding="utf-8")
            env = os.environ.copy()
            if shutil.which("pdflatex") is None:
                binaries = sorted(Path.home().glob(
                    ".local/texlive/*/bin/*/pdflatex"
                ), reverse=True)
                if binaries:
                    env["PATH"] = os.pathsep.join((
                        str(binaries[0].parent), env["PATH"],
                    ))
            command = ["sh", str(work / driver.name)]
            if separate:
                command.append("--separate")
            if zip_driver:
                command += ["--no-clipboard",
                            str(temporary / "manuscript.zip")]
            subprocess.run(command, cwd=work, env=env, check=True)
            if zip_driver:
                with zipfile.ZipFile(temporary / "manuscript.zip") as archive:
                    archive.extractall(submission)
                combined = temporary / "manuscript.pdf"
                standalone = temporary / "manuscript-separate"
                supplement_pdf = "supplement.pdf"
            else:
                copy_image_files(
                    work / master.relative_to(project), submission,
                )
                combined = work / master.with_suffix(".pdf").name
                standalone = work
                supplement_pdf = "suppinfo.pdf"
            # }}}
        else:
            if source.is_file() and not master.with_suffix(".dep").is_file():
                raise ValueError(f"No manuscript build driver for {master}")
            copy_image_files(master, submission, output_master="ms.tex")
        # Keep the compiled bibliography in the upload. A source-only
        # recovery export can still include the inputs needed to run BibTeX.
        if any((submission / filename).is_file() for filename in (
            master.with_suffix(".bbl").name, "ms.bbl",
        )):
            for path in submission.rglob("*"):
                if path.is_file() and path.suffix.lower() in {".bib", ".bst"}:
                    path.unlink()
        with tarfile.open(temporary / (name + ".tgz"), "w:gz") as archive:
            archive.add(submission, arcname=name)
        shutil.copytree(submission, output, dirs_exist_ok=True)
        shutil.copy2(temporary / (name + ".tgz"), project)
        print(project / (name + ".tgz"))
        if build:
            shutil.copy2(combined, project / (name + ".pdf"))
            print(project / (name + ".pdf"))
            if separate:
                separate_dir = output.with_name(name + "-separate")
                separate_dir.mkdir(exist_ok=True)
                for filename in ("paper.pdf", supplement_pdf):
                    shutil.copy2(standalone / filename, separate_dir)
                    print(separate_dir / filename)
