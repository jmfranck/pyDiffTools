import base64
import hashlib
import io
import json
from subprocess import CompletedProcess
import tarfile

import pytest

from pydifftools import mathjax


@pytest.mark.parametrize("legacy", [False, True])
def test_refresh_mathjax_provisions_or_upgrades(tmp_path, monkeypatch, legacy):
    legacy_script = tmp_path / "MathJax-3.1.2/es5/tex-mml-chtml.js"
    if legacy:
        legacy_script.parent.mkdir(parents=True)
        legacy_script.write_text("original")
    monkeypatch.setattr(
        mathjax.subprocess, "run",
        lambda *a, **kw: CompletedProcess(
            a, 0, '<script defer type="text/javascript"\n'
            " src='https://cdn.jsdelivr.net/npm/mathjax@4/tex-chtml.js'>"
            "</script>",
        ),
    )
    responses = {}
    archives = []
    for package, version, file in (
        ("mathjax", "4.1.3", "tex-chtml.js"),
        ("@mathjax/mathjax-newcm-font", "4.1.4", "chtml/woff2/font.woff2"),
    ):
        content = io.BytesIO()
        with tarfile.open(fileobj=content, mode="w:gz") as bundle:
            entry = tarfile.TarInfo(f"package/{file}")
            entry.size = 5
            bundle.addfile(entry, io.BytesIO(b"asset"))
        archive = content.getvalue()
        digest = base64.b64encode(hashlib.sha512(archive).digest()).decode()
        tarball = f"{mathjax.REGISTRY}/{file}.tgz"
        release = {
            "dist": {"tarball": tarball, "integrity": f"sha512-{digest}"}
        }
        if package == "mathjax":
            release["dependencies"] = {"@mathjax/mathjax-newcm-font": "^4.1.3"}
        responses[tarball] = archive
        responses[f"{mathjax.REGISTRY}/{package.replace('/', '%2F')}"] = (
            json.dumps({"versions": {version: release, "5.0.0": {}}}).encode()
        )

    def fetch(request, **_):
        if isinstance(request, str):
            archives.append(request)
            return io.BytesIO(responses[request])
        return io.BytesIO(responses[request.full_url])

    monkeypatch.setattr(mathjax, "urlopen", fetch)
    if legacy:
        assert mathjax.local_mathjax(tmp_path)[0] == (3, 1, 2)
    else:
        assert mathjax.local_mathjax(tmp_path)[0] == ()
    mathjax.refresh_mathjax(tmp_path)
    version, script, header = mathjax.local_mathjax(tmp_path)
    assert version == (4, 1, 3)
    assert (tmp_path / script).read_bytes() == b"asset"
    assert "paths.fonts" in header.read_text()
    assert (
        header.parent / "fonts/mathjax-newcm-font/chtml/woff2/font.woff2"
    ).read_bytes() == b"asset"
    if legacy:
        assert legacy_script.read_text() == "original"
    assert len(archives) == 2
    mathjax.refresh_mathjax(tmp_path)
    assert len(archives) == 2


def test_failed_download_preserves_the_installed_copy(tmp_path, monkeypatch):
    legacy = tmp_path / "MathJax-3.1.2/es5/tex-mml-chtml.js"
    legacy.parent.mkdir(parents=True)
    legacy.touch()
    monkeypatch.setattr(
        mathjax.subprocess, "run",
        lambda *a, **kw: CompletedProcess(
            a, 0, '<script src="https://cdn.jsdelivr.net/npm/mathjax@4.1.3/'
            'tex-chtml.js"></script>',
        ),
    )
    monkeypatch.setattr(
        mathjax, "registry_release", lambda *a: ("4.1.3", {
            "dist": {
                "tarball": f"{mathjax.REGISTRY}/mathjax.tgz",
                "integrity": "sha512-invalid",
            },
        }),
    )
    monkeypatch.setattr(
        mathjax, "urlopen", lambda *a, **kw: io.BytesIO(b"bad")
    )
    mathjax.refresh_mathjax(tmp_path)
    assert mathjax.local_mathjax(tmp_path)[0] == (3, 1, 2)
    assert not list((tmp_path / mathjax.CACHE_DIR).iterdir())
