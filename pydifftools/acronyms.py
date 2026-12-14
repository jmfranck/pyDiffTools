"""Read a manuscript glossary and expand first uses in the CPB preview."""

from pathlib import Path
import re

from lxml import html
import yaml


# also used by continuous.run_pandoc and tests/test_acronyms.py
def load_acronyms(metadata, source_dir):
    if not isinstance(metadata, dict) or "acronyms-file" not in metadata:
        return {}
    declared = metadata["acronyms-file"]
    if not isinstance(declared, str) or not declared.strip():
        raise ValueError("acronyms-file must be a path to a YAML glossary")
    path = Path(source_dir, declared)
    try:
        glossary = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise ValueError(
            f"Cannot read acronym glossary {path}: {exc}"
        ) from exc
    if not isinstance(glossary, dict) or not isinstance(
        glossary.get("acronyms"), dict
    ):
        raise ValueError(f"{path} must contain an 'acronyms' mapping")
    singular = {}
    for key, entry in glossary["acronyms"].items():
        if (
            not isinstance(key, str) or not key.strip()
            or not isinstance(entry, dict)
            or not all(
                isinstance(entry.get(field), str) and entry[field].strip()
                for field in ("short", "long")
            )
        ):
            raise ValueError(
                f"{path}: acronym {key!r} needs short and long text"
            )
        short = entry["short"].strip()
        if short in singular:
            raise ValueError(f"{path}: duplicate acronym short form {short!r}")
        singular[short] = (key, entry["long"].strip())
    return {
        **{short + "s": (key, long + "s")
           for short, (key, long) in singular.items()},
        **singular,
    }


# also used by continuous.run_pandoc and tests/test_acronyms.py
def expand_acronyms(page, forms, nonce):
    root = html.document_fromstring(page)
    marker = re.escape(nonce) + r"\d+X"
    alternatives = "|".join(
        map(re.escape, sorted(forms, key=len, reverse=True))
    )
    words = re.compile(rf"(?<!\w)({marker})?({alternatives})(?!\w)")
    seen = set()
    changed = False
    # {{{ Walk rendered prose in reading order, including the abstract.
    # Test the containing element of tails so prose after excluded tags
    # remains eligible. Keep source markers in the text before expansions.
    for node in root.xpath("//body//text()"):
        if not words.search(node):
            continue
        parent = node.getparent()
        following = parent[0] if len(parent) else None
        container = parent
        if node.is_tail:
            following = parent.getnext()
            container = parent.getparent()
        if any(
            element.tag in {
                "a", "abbr", "code", "h1", "h2", "h3", "h4", "h5", "h6",
                "kbd", "math", "nav", "pre", "samp", "script", "style", "sub",
            }
            or element.get("id") in {"refs", "TOC"}
            or set(element.get("class", "").split()).intersection({
                "author", "citation", "csl-bib-body", "csl-entry", "math",
                "comment-left", "comment-right", "comment-overlay",
            })
            for element in (container, *container.iterancestors())
        ):
            continue

        def expand(hit):
            short = hit[2]
            if (
                short in {"TE", "TM"} and hit.end() == len(node)
                and following is not None and (
                    following.tag == "sub"
                    or (following.tag == "math" and following.xpath(
                        "string(.//annotation)"
                    ).startswith("_"))
                    or ("math" in following.get("class", "").split()
                        and following.text_content().startswith(r"\(_"))
                )
            ):
                return hit[0]
            key, long = forms[short]
            if key in seen:
                return hit[0]
            seen.add(key)
            if (
                (node[:hit.start()].endswith("(")
                 and node[hit.end():].startswith(")"))
                or re.match(
                    rf"\s*\({re.escape(long)}\)",
                    re.sub(marker, "", node[hit.end():]),
                    flags=re.IGNORECASE,
                )
            ):
                return hit[0]
            return f"{hit[0]} ({long})"

        updated = words.sub(expand, node)
        if updated != node:
            changed = True
            if node.is_tail:
                parent.tail = updated
            else:
                parent.text = updated
    # }}}
    if changed:
        return html.tostring(root.getroottree(), encoding="unicode")
    return page
