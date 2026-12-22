"""Copy local dependencies recorded by the LaTeX snapshot package."""

from pathlib import Path
import re
import shutil


# Also used by: tests/test_arxiv_export.py via the prebuilt TeX CLI path.
def copy_image_files(master, target, *, output_master=None):
    if r"\RequirePackage{snapshot}" not in master.read_text(encoding="utf-8"):
        raise RuntimeError(f"{master} must load the snapshot package")
    target.mkdir(parents=True, exist_ok=True)
    root = master.parent
    dependencies = master.with_suffix(".dep").read_text(encoding="utf-8")
    for kind, name in re.findall(
        r"^\s*\*\{(file|package)\}\s*\{([^}]+)\}", dependencies, re.M,
    ):
        source = root / name
        if not source.suffix:
            extension = ".tex" if kind == "file" else ".sty"
            candidate = source.with_suffix(extension)
            if candidate.is_file():
                source = candidate
        if source == master or not source.is_file():
            continue
        source = source.resolve()
        if not source.is_relative_to(root):
            continue
        destination = target / source.relative_to(root)
        if output_master and source == master.with_suffix(".bbl"):
            destination = target / Path(output_master).with_suffix(".bbl")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
    shutil.copy2(master, target / (output_master or master.name))
