from .line_alignment import align_line_breaks
from .wrapping_options import (
    DEFAULT_WIDTH, DEFAULT_DESIRED_WIDTH,
    DEFAULT_TRAILING_DEPENDENT_PHRASE,
)


def match_text(
    reference,
    current,
    filetype,
    wrapnumber=DEFAULT_WIDTH,
    trailing_dependent_phrase=DEFAULT_TRAILING_DEPENDENT_PHRASE,
    desired_width=DEFAULT_DESIRED_WIDTH,
):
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
        pieces.extend((current[position : result["start"]], result["aligned"]))
        position = result["stop"]
    pieces.append(current[position:])
    return "".join(pieces)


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
