import re
from dataclasses import replace

from .line_alignment import align_line_breaks, minimal_opcodes
from .wrap_sentences import MarkdownBlock, markdown_blocks, markdown_syntax
from .wrapping_options import (
    DEFAULT_WIDTH, DEFAULT_DESIRED_WIDTH,
    DEFAULT_TRAILING_DEPENDENT_PHRASE,
)


# also used by: git_gd_moves.py to align moved text before comparison
def match_text(
    reference,
    current,
    filetype,
    wrapnumber=DEFAULT_WIDTH,
    trailing_dependent_phrase=DEFAULT_TRAILING_DEPENDENT_PHRASE,
    desired_width=DEFAULT_DESIRED_WIDTH,
):
    def match_body(reference, current):
        if reference == current:
            return current
        results = align_line_breaks(
            reference,
            current,
            filetype,
            width=wrapnumber if filetype == "latex" else None,
            punctuation_slop=trailing_dependent_phrase,
            preserve_reference_lines=True,
            desired_width=desired_width,
            alignment_only=filetype == "markdown",
        )
        if all(result["aligned"] == result["before"] for result in results):
            return current
        pieces = []
        position = 0
        for result in results:
            pieces.extend((
                current[position : result["start"]], result["aligned"],
            ))
            position = result["stop"]
        pieces.append(current[position:])
        return "".join(pieces)

    def match_blocks(reference, current):
        if reference == current:
            return current

        # {{{ Match sibling containers around anchors with identical words.
        # Recurse only where both sides have corresponding container kinds.
        # The ordinary matcher still handles ranges where structure changed.
        def structures(text):
            syntax = markdown_syntax(text)
            protected = syntax.comments + syntax.equations + syntax.literal
            position = 0
            for block in markdown_blocks(text, targets=syntax.image_targets):
                if block.children and any(
                    a <= position + len(block.prefix) - 1 < b
                    for a, b in protected
                ):
                    yield MarkdownBlock(block.text, "raw")
                else:
                    yield block
                position += len(block.text)

        def kind(block):
            return "quote" if block.kind == "lazy_quote" else block.kind

        def inner(block):
            return "".join(child.text for child in block.children)

        def anchors(blocks):
            return [
                kind(block) + ": " + (
                    " ".join(anchors(block.children)) if block.children
                    else " ".join(block.text.split())
                )
                for block in blocks
            ]

        new = list(structures(current))
        if not any(block.children for block in new):
            return match_body(reference, current)
        old = list(structures(reference))
        output = []
        for _, a, b, c, d in minimal_opcodes(anchors(old), anchors(new)):
            if [kind(block) for block in old[a:b]] != [
                kind(block) for block in new[c:d]
            ]:
                output.append(match_body(
                    "".join(block.text for block in old[a:b]),
                    "".join(block.text for block in new[c:d]),
                ))
                continue
            for before, after in zip(old[a:b], new[c:d]):
                if before.children and after.children:
                    body = inner(after)
                    matched = match_blocks(inner(before), body)
                    if matched == body:
                        output.append(after.text)
                        continue
                    # A one-line quote does not express a continuation
                    # style. Use the reference style with the target marker.
                    if (
                        before.kind == "quote" and after.kind == "lazy_quote"
                        and len(after.text.splitlines()) == 1
                    ):
                        after = replace(
                            after, kind="quote", continuation=after.prefix,
                        )
                    restored = after.restore(matched, strict=False)
                    # Preserve the target's exact spelling of markers on
                    # lines whose stripped content stayed the same.
                    original_rows = after.text.splitlines(keepends=True)
                    body_rows = body.splitlines(keepends=True)
                    restored_rows = restored.splitlines(keepends=True)
                    matched_rows = matched.splitlines(keepends=True)
                    if (
                        len(original_rows) == len(body_rows)
                        and len(restored_rows) == len(matched_rows)
                    ):
                        for tag, i, j, k, l in minimal_opcodes(
                            body_rows, matched_rows,
                        ):
                            if tag == "equal":
                                restored_rows[k:l] = original_rows[i:j]
                        restored = "".join(restored_rows)
                    output.append(restored)
                elif after.kind == "raw":
                    output.append(after.text)
                else:
                    output.append(match_body(before.text, after.text))
        # }}}
        return "".join(output)

    if filetype == "markdown":
        # {{{ Align block-scalar abstracts as Markdown with the YAML margin
        # removed. This also accepts a tab in place of that margin in a
        # damaged copy. Other metadata stays protected by the body matcher.
        scalar = re.compile(
            r"""^(?:abstract|'abstract'|"abstract"):[ \t]*[|>]"""
            r"(?:([1-9])[-+]?|[-+]([1-9])?)?[ \t]*(?:#[^\r\n]*)?\r?\n"
            r"((?:[ \t][^\r\n]*\r?\n|\r?\n)*)",
            re.MULTILINE,
        )

        def abstract(text):
            front_matter = re.match(
                r"\A\ufeff?---[ \t]*\r?\n(.*?)^(?:---|\.\.\.)[ \t]*\r?$",
                text, re.MULTILINE | re.DOTALL,
            )
            if not front_matter:
                return
            match = scalar.search(text, *front_matter.span(1))
            if not match:
                return
            first_indent = re.search(r"^([ \t]+)\S", match[3], re.MULTILINE)
            if first_indent:
                indent = int(
                    match[1] or match[2] or len(first_indent[1])
                )
                return match.span(3), indent, re.sub(
                    rf"^(?: {{{indent}}}| {{0,{indent - 1}}}\t)", "",
                    match[3], flags=re.MULTILINE,
                )

        old_abstract, new_abstract = abstract(reference), abstract(current)
        if old_abstract and new_abstract:
            (start, stop), indent, body = new_abstract
            matched = match_blocks(old_abstract[2], body)
            if matched != body or re.search(
                rf"^ {{0,{indent - 1}}}\t", current[start:stop], re.MULTILINE,
            ):
                current = (
                    current[:start]
                    + MarkdownBlock(
                        current[start:stop], "yaml",
                        " " * indent, " " * indent,
                    ).restore(matched, strict=False)
                    + current[stop:]
                )
        # }}}
        return match_blocks(reference, current)
    return match_body(reference, current)


# also used by: pydifftools/git_gd_moves.py for the left copy.
def run(
    arguments,
    wrapnumber=DEFAULT_WIDTH,
    trailing_dependent_phrase=DEFAULT_TRAILING_DEPENDENT_PHRASE,
    desired_width=DEFAULT_DESIRED_WIDTH,
):
    with open(arguments[0], encoding="utf-8", newline="") as fp:
        reference = fp.read()
    with open(arguments[1], encoding="utf-8", newline="") as fp:
        current = fp.read()
    filetype = (
        "markdown" if arguments[1].endswith((".md", ".qmd")) else "latex"
    )
    matched = match_text(
        reference, current, filetype, wrapnumber,
        trailing_dependent_phrase, desired_width,
    )
    if matched == current:
        return
    with open(arguments[1], "w", encoding="utf-8", newline="") as fp:
        fp.write(matched)
