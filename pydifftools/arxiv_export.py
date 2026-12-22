"""Build arXiv submissions with a switchable REVTeX master."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile

import yaml

from .command_registry import register_command
from .copy_files import copy_image_files
from .pandoc_filters import global_filters


TEMPLATE = Path(__file__).with_name("arxiv_template")


class LatexUnavailable(RuntimeError):
    """The source can be packaged even when TeX is unavailable."""


# also used by: tests/test_arxiv_export.py to verify real Pandoc headings.
def canonical_supplement_heading(text):
    """Normalize the Markdown section heading before the Pandoc export."""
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
        return text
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
    help={"master": "Markdown draft (default: content.md) or TeX master",
          "separate": "Also build separate paper and supplement PDFs",
          "source": "Markdown draft to use with an explicit TeX master"},
    filename_extensions={"master": [".md", ".tex"], "source": ".md"},
    argument_options={"master": {"nargs": "?", "metavar": "INPUT"}},
)
def arxiv(master, separate=False, source=None):
    if master is None or Path(master).suffix.lower() == ".md":
        if master is not None and source is not None:
            raise ValueError("Specify the Markdown draft once")
        source = Path(master or source or "content.md").resolve(strict=True)
        project = source.parent
        master = next((project / name for name in (
            "ms.tex", "main.tex", "arxiv/main.tex",
        ) if (project / name).is_file()), TEMPLATE / "ms.tex")
    else:
        master = Path(master)
        if not master.suffix:
            master = master.with_suffix(".tex")
        master = master.resolve(strict=True)
        project = master.parent
        if master.parent.name == "arxiv":
            project = master.parent.parent
        source = (Path(source).resolve(strict=True) if source is not None
                  else project / "content.md")
    build = source.is_file()
    if separate and not build:
        raise ValueError("--separate requires a Markdown draft")
    name = project.name + "_forarxiv"
    output = project / name

    with tempfile.TemporaryDirectory(prefix="pydifft-arxiv-") as tmp:
        temporary = Path(tmp)
        submission = temporary / name
        built_pdf = False
        if build:
            # {{{ Convert Markdown using the project's optional Pandoc assets.
            # Stale TeX products cannot supply citations, labels, or figures.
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
            shutil.copy2(master, work / master.name)
            front = re.match(r"\A---\s*\n(.*?)\n(?:---|\.\.\.)\s*\n", draft,
                             re.S)
            metadata = yaml.safe_load(front[1]) or {} if front else {}
            nested = master.parent.name == "arxiv"
            if nested:
                reader = work / "arxiv/reader.lua"
                template = work / "arxiv/frontmatter.latex"
                export = work / "arxiv/export.lua"
                tables = work / "arxiv/tables.lua"
                for asset in ("new.bst", "manuscript-unicode.tex"):
                    shutil.copy2(master.parent / asset, work)
            else:
                reader, template, export, tables = (
                    work / "filters" / asset if
                    (work / "filters" / asset).is_file() else TEMPLATE / asset
                    for asset in ("pdf-reader.lua", "pdf-frontmatter.latex",
                                  "pdf-export.lua", "pdf-tables.lua")
                )
                for asset in ("new.bst", "pygments.sty"):
                    if not (work / asset).is_file():
                        shutil.copy2(TEMPLATE / asset, work)
                bibs = metadata.get("bibliography", "references.bib")
                if isinstance(bibs, str):
                    bibs = [bibs]
                if bibs != ["references.bib"]:
                    (work / "references.bib").write_text("\n".join(
                        (source.parent / bib).read_text(encoding="utf-8")
                        for bib in bibs
                    ), encoding="utf-8")
            command = ["pandoc", "--from=" + str(reader), "--to=json"]
            if nested:
                command += [
                    "--metadata-file", str(work / "acronyms.yaml"),
                    "--lua-filter", str(work / "arxiv/manuscript-export.lua"),
                ]
            document = subprocess.run(
                command,
                cwd=work, input=draft, text=True, stdout=subprocess.PIPE,
                check=True,
            ).stdout
            if nested:
                document = subprocess.run(
                    [sys.executable, str(work / "arxiv/prepare.py")],
                    cwd=work, input=document, text=True,
                    stdout=subprocess.PIPE, check=True,
                ).stdout
            # }}}
            # {{{ Convert actual SVG image nodes, preserving IDs and captions.
            # Rewrite the Pandoc AST so ordinary links and code stay verbatim.
            document = json.loads(document)
            pending = [document["blocks"], document["meta"]]
            converted = set()
            figure_paths = set()
            while pending:
                value = pending.pop()
                if isinstance(value, list):
                    pending.extend(value)
                elif isinstance(value, dict):
                    if value.get("t") == "Image":
                        target = value["c"][2]
                        svg = work / target[0]
                        if svg.suffix.lower() == ".svg":
                            if (not svg.is_file()
                                    or not svg.resolve().is_relative_to(work)):
                                raise ValueError(
                                    f"Missing local SVG {target[0]}",
                                )
                            pdf = svg.with_suffix(".pdf")
                            if svg not in converted:
                                subprocess.run([
                                    "inkscape", str(svg),
                                    "--export-filename=" + str(pdf),
                                ], check=True)
                                converted.add(svg)
                            target[0] = pdf.relative_to(work).as_posix()
                        figure_paths.add((work / target[0]).resolve())
                    pending.extend(value.values())
            # }}}
            command = [
                "pandoc", "--from=json", "--to=latex", "--standalone",
                "--natbib", "--number-sections", "--no-highlight",
                "--lua-filter", str(export),
            ]
            if nested:
                command += ["--lua-filter", str(work / "arxiv/acronyms.lua")]
            command += [
                token for path in global_filters(metadata, source)
                for token in ("--lua-filter", path)
            ]
            command += ["--filter", "pandoc-crossref", "--lua-filter",
                        str(tables), "--template", str(template)]
            if nested:
                command += ["--lua-filter", str(work / "arxiv/captions.lua")]
            rendered = subprocess.run(
                command, cwd=work, input=json.dumps(document), text=True,
                stdout=subprocess.PIPE, check=True,
            ).stdout
            # {{{ Split Pandoc output at the template and filter markers.
            # Pandoc has already resolved citations across the whole draft.
            if nested:
                front_name, body_name, supp_name = (
                    "frontmatter.tex", "manuscript-body.tex",
                    "supplement-body.tex",
                )
                marker = "%% EIGENMODE "
            else:
                front_name, body_name, supp_name = (
                    "content-frontmatter.tex", "content.tex",
                    "supp_content.tex",
                )
                marker = "%% RM_ESR "
            frontmatter, found, body = rendered.partition(
                "\n" + marker + "MANUSCRIPT\n",
            )
            if not found:
                raise ValueError("Pandoc output lacks the manuscript marker")
            body, found, supplement = body.partition(
                "\n" + marker + "SUPPLEMENT\n",
            )
            if not found and (separate or nested):
                raise ValueError("The draft needs Supporting Information")
            (work / front_name).write_text(
                (frontmatter if found else frontmatter.replace(
                    r"\hassitrue", r"\hassifalse",
                )) + "\n",
                encoding="utf-8",
            )
            for filename, fragment in (
                (body_name, body), (supp_name, supplement),
            ):
                lines = []
                wide = False
                placement = ""
                for line in fragment.splitlines(keepends=True):
                    if line.rstrip() == marker + "WIDE FIGURE":
                        wide = True
                        continue
                    if line.startswith(marker + "FIGURE PLACEMENT "):
                        placement = line.split()[-1]
                        continue
                    if wide and line.startswith((
                        r"\begin{figure}", r"\end{figure}",
                    )):
                        line = line.replace("{figure}", "{figure*}", 1)
                        if line.startswith(r"\end"):
                            wide = False
                    if placement and line.startswith(r"\begin{figure"):
                        line = line.rstrip() + "[" + placement + "]\n"
                        placement = ""
                    lines.append(line)
                (work / filename).write_text("".join(lines), encoding="utf-8")
            # }}}
            # {{{ Prepare the bibliography once, then resolve cross-references.
            env = os.environ.copy()
            if shutil.which("pdflatex") is None:
                binaries = sorted(Path.home().glob(
                    ".local/texlive/*/bin/*/pdflatex"
                ), reverse=True)
                if binaries:
                    env["PATH"] = os.pathsep.join((
                        str(binaries[0].parent), env["PATH"],
                    ))
            tex = master.read_text(encoding="utf-8")
            job = master.stem
            jobs = {job: master.name}
            supplement_job = "supplement" if nested else "suppinfo"
            if separate:
                for name_, title in (("paper", "Paper"),
                                     (supplement_job, "Supplement")):
                    switch = re.search(
                        rf"\\ifdefined\\(\w*Separate{title}|Standalone{title})"
                        r"\b",
                        tex,
                    )
                    if switch is None:
                        raise ValueError(
                            f"{master.name} has no {title} switch",
                        )
                    jobs[name_] = rf"\def\{switch[1]}{{}}\input{{{job}}}"

            def latex_pass(name_, tex_input, *flags):
                if not shutil.which("pdflatex", path=env["PATH"]):
                    raise LatexUnavailable("pdfLaTeX was not found")
                result = subprocess.run([
                    "pdflatex", "-interaction=nonstopmode", "-halt-on-error",
                    "-no-shell-escape", "-recorder", "-jobname=" + name_,
                    *flags, tex_input,
                ], cwd=work, env=env, text=True, errors="replace",
                    stdout=subprocess.PIPE)
                if result.returncode:
                    missing = re.search(
                        r"LaTeX Error: File .([^'\n]+\.(?:sty|cls|def|fd))"
                        r"' not found", result.stdout,
                    )
                    if missing:
                        raise LatexUnavailable(
                            f"TeX package file {missing[1]} was not found",
                        )
                    tail = "\n".join(result.stdout.splitlines()[-35:])
                    raise RuntimeError(f"pdfLaTeX failed for {name_}\n{tail}")

            try:
                latex_pass(job, master.name, "-draftmode")
                bibunits = r"\arxivbibunit" in tex
                aux_files = sorted(work.glob(f"{job}-bu*.aux"))
                if not bibunits:
                    aux_files.extend(sorted(work.glob("bu*.aux")))
                    aux_files.append(work / (job + ".aux"))
                for aux in aux_files:
                    if re.search(
                        r"^\\citation\{",
                        aux.read_text(encoding="utf-8"), re.M,
                    ):
                        if not shutil.which("bibtex", path=env["PATH"]):
                            raise LatexUnavailable("BibTeX was not found")
                        subprocess.run(["bibtex", aux.stem], cwd=work, env=env,
                                       check=True)
                if bibunits:
                    bibliographies = []
                    for unit in (1, 2):
                        bbl = work / f"{job}-bu{unit}.bbl"
                        bibliographies.append(bbl.read_text(encoding="utf-8")
                                              if bbl.is_file() else "")
                    if any(bibliographies):
                        (work / f"{job}.bbl").write_text(
                            "\\ifcase\\arxivbibunit\\relax\n\\or\n"
                            + "\\or\n".join(bibliographies) + "\\fi\n",
                            encoding="utf-8",
                        )
                        if separate:
                            for name_, bbl in zip(("paper", supplement_job),
                                                  bibliographies):
                                (work / (name_ + ".bbl")).write_text(
                                    bbl, encoding="utf-8",
                                )
                for _ in range(3):
                    for name_, tex_input in jobs.items():
                        latex_pass(name_, tex_input)
                for name_ in jobs:
                    warnings = re.findall(
                        r"(?:LaTeX|Package natbib) Warning: "
                        r"(?:Reference |Citation |There were "
                        r"(?:undefined|multiply-defined)|Author undefined)"
                        r"[^\n]*|^Missing character:[^\n]*",
                        (work / (name_ + ".log")).read_text(encoding="utf-8",
                                                            errors="replace"),
                        re.M,
                    )
                    if warnings:
                        raise RuntimeError(
                            f"Unresolved TeX diagnostics in {name_}:\n"
                            + "\n".join(dict.fromkeys(warnings))
                        )
                built_pdf = True
            except LatexUnavailable as exc:
                print(
                    f"{exc}. The source archives will still be written. "
                    f"After extracting one, try texliveonfly {master.name} "
                    "or install the missing TeX packages and rerun the build.",
                    file=sys.stderr,
                )
            # }}}
            # {{{ Collect the local inputs recorded by pdfLaTeX.
            # Preserve source inputs when TeX is unavailable.
            inputs = {
                (work / line[6:]).resolve()
                for line in (work / (job + ".fls")).read_text().splitlines()
                if line.startswith("INPUT ")
            } if built_pdf else figure_paths | {
                path for path in work.rglob("*") if path.suffix in {
                    ".tex", ".sty", ".cls", ".bib", ".bst", ".bbl",
                }
            }
            inputs.update(work / filename for filename in (
                master.name, front_name, body_name, supp_name,
            ))
            for path in inputs:
                if (path.is_relative_to(work) and path.is_file()
                        and path.suffix.lower() not in {".aux", ".out"}):
                    destination = submission / path.relative_to(work)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, destination)
            # }}}
        else:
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
        with zipfile.ZipFile(temporary / (name + ".zip"), "w",
                             zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(submission.rglob("*")):
                if path.is_file():
                    archive.write(path, path.relative_to(submission))
        shutil.copytree(submission, output, dirs_exist_ok=True)
        for extension in (".zip", ".tgz"):
            shutil.copy2(temporary / (name + extension), project)
            print(project / (name + extension))
        if built_pdf:
            shutil.copy2(work / (job + ".pdf"),
                         project / (name + ".pdf"))
            print(project / (name + ".pdf"))
            if separate:
                separate_dir = output.with_name(name + "-separate")
                separate_dir.mkdir(exist_ok=True)
                for filename in ("paper.pdf", supplement_job + ".pdf"):
                    shutil.copy2(work / filename, separate_dir)
                    print(separate_dir / filename)
