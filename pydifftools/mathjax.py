"""Local MathJax bundles for CPB previews."""

import base64
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

from lxml import html


CACHE_DIR = ".pydifft-mathjax"
VERSION = r"[0-9]+(?:\.[0-9]+){0,2}"
REGISTRY = "https://registry.npmjs.org"


# also used by: local_mathjax and the updater's registry version comparison.
def version_key(version):
    return tuple(map(int, version.split(".")))


# also used by: continuous.run_pandoc and refresh_mathjax's version check.
def local_mathjax(source_dir):
    """Return the newest usable version, its relative URL and config header."""
    candidates = []
    for folder in (source_dir / CACHE_DIR).glob("*"):
        if not re.fullmatch(VERSION, folder.name):
            continue
        try:
            entry = (folder / "entrypoint").read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            continue
        if (folder / urlsplit(entry).path).is_file():
            candidates.append((
                version_key(folder.name),
                f"{folder.relative_to(source_dir).as_posix()}/{entry}",
                folder / "header.html",
            ))
    for folder in source_dir.glob("MathJax-*"):
        version = folder.name.removeprefix("MathJax-")
        if not re.fullmatch(VERSION, version):
            continue
        for entry in ("es5/tex-mml-chtml.js", "tex-mml-chtml.js"):
            if (folder / entry).is_file():
                candidates.append((
                    version_key(version), f"{folder.name}/{entry}", None,
                ))
                break
    return max(candidates, key=lambda entry: entry[:2], default=((), "", None))


def registry_release(package, requested):
    """Find the newest stable release matching Pandoc or a font dependency."""
    minimum = version_key(requested.lstrip("^"))
    prefix = minimum[:1] if requested.startswith("^") else minimum
    request = Request(
        f"{REGISTRY}/{quote(package, safe='@')}",
        headers={"Accept": "application/vnd.npm.install-v1+json"},
    )
    with urlopen(request, timeout=10) as response:
        releases = json.load(response)["versions"]
    version = max(
        (version for version in releases
         if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
         and version_key(version)[:len(prefix)] == prefix
         and version_key(version) >= minimum),
        key=version_key,
    )
    return version, releases[version]


def unpack_bundle(release, directory):
    url = release["dist"]["tarball"]
    if not url.startswith(REGISTRY + "/"):
        raise ValueError("unexpected MathJax archive host")
    with urlopen(url, timeout=15) as response:
        archive = response.read()
    digest = base64.b64encode(hashlib.sha512(archive).digest()).decode("ascii")
    if release["dist"]["integrity"] != f"sha512-{digest}":
        raise ValueError("MathJax archive checksum mismatch")
    with tempfile.TemporaryDirectory(dir=directory.parent) as staging:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as bundle:
            bundle.extractall(
                staging, filter="data",
                members=(
                    item for item in bundle if item.isfile() or item.isdir()
                ),
            )
        (Path(staging) / "package").rename(directory)


# also used by: continuous.cpb as its background thread target.
def refresh_mathjax(source_dir):
    """Install the newer bundle Pandoc references or provision a first copy."""
    try:
        # {{{ Get the default URL from a local Pandoc conversion.
        # Use the parsed src attribute because templates change tag formatting.
        # jsDelivr and older Cloudflare URLs encode the version differently.
        page = subprocess.run(
            ["pandoc", "--from=markdown", "--to=html", "--standalone",
             "--mathjax"],
            input="$x$\n", text=True, capture_output=True, check=True,
            timeout=10,
        ).stdout
        for src in html.document_fromstring(page).xpath("//script/@src"):
            url = urlsplit(src)
            match = re.search(
                rf"/(?:mathjax[@/])(?P<version>{VERSION})/"
                r"(?P<script>(?:es5/)?[\w.-]+\.js)$",
                url.path, re.IGNORECASE,
            )
            if match:
                break
        else:
            return
        # }}}

        installed, _, _ = local_mathjax(source_dir)
        version = match["version"]
        if (
            installed[:1] > version_key(version)[:1]
            or (version.count(".") == 2 and version_key(version) <= installed)
        ):
            return
        version, bundle = registry_release("mathjax", version)
        if version_key(version) <= installed:
            return

        # {{{ Publish a complete installation atomically.
        # MathJax loads extra components and fonts relative to the bundle.
        # Preserve each bundle's layout and expose only complete installs.
        cache = source_dir / CACHE_DIR
        cache.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(
            dir=cache, prefix=".download-",
        ) as tmp:
            staging = Path(tmp)
            unpack_bundle(bundle, staging / "mathjax")
            entry = "mathjax/" + match["script"]
            if not (staging / entry).is_file():
                raise ValueError(f"MathJax {version} is missing {entry}")
            for package, constraint in bundle.get("dependencies", {}).items():
                if not re.fullmatch(r"@mathjax/mathjax-[\w-]+-font", package):
                    continue
                _, font = registry_release(package, constraint)
                (staging / "fonts").mkdir(exist_ok=True)
                unpack_bundle(font, staging / "fonts" / package.split("/")[1])
            if (staging / "fonts").is_dir():
                fonts = json.dumps(f"{CACHE_DIR}/{version}/fonts")
                # Chrome blocks the speech worker's imports on file: pages.
                # Give assistive technology MathML on that origin.
                (staging / "header.html").write_text(
                    "<script>window.MathJax ??= {}; MathJax.loader ??= {}; "
                    "MathJax.loader.paths ??= {}; MathJax.loader.paths.fonts "
                    f"??= new URL({fonts}, document.baseURI).href; "
                    "if (location.protocol === 'file:') { "
                    "MathJax.options ??= {}; "
                    "MathJax.options.menuOptions ??= {}; "
                    "MathJax.options.menuOptions.settings ??= {}; "
                    "Object.assign(MathJax.options.menuOptions.settings, "
                    "{speech: false, braille: false, assistiveMml: true}); "
                    "}</script>\n",
                    encoding="utf-8",
                )
            if url.query:
                entry += "?" + url.query
            (staging / "entrypoint").write_text(entry, encoding="utf-8")
            try:
                staging.rename(cache / version)
            except OSError:
                if not (cache / version / "entrypoint").is_file():
                    raise
        # }}}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError,
            tarfile.TarError) as exc:
        print(f"cpb: MathJax download unavailable: {exc}", file=sys.stderr)
