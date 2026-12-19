"""Word-wise three-way merge of Git conflicts, resolved in gvim.

The right-hand pane is a word-level merge of the full base, local and
remote files (Git's index stages 1-3).  Moves are found first, separately
for base→local and base→remote, so that text one side moved and the other
side edited in place can be shown, with both sets of edits, at both ends
of the move -- even where Git reported no conflict.
"""

from bisect import bisect_left, bisect_right
from itertools import product
from pathlib import Path
import re
import subprocess
import tempfile

from .command_registry import register_command
from .line_alignment import align_line_breaks, minimal_opcodes
from .wrap_sentences import markdown_syntax, structural_rows

# keys of the tokens for line breaks that matter (blank line, other)
BREAKS = ("¶", "↵")


def tokenize(text, filetype="markdown", *, with_comment_gaps=False):
    """Split text into (key, word, gap) tokens.

    Line breaks that matter to the typesetting -- blank lines, and breaks
    next to headers, list items, fences and other lines that
    classify_lines will not rewrap -- become tokens of their own, with key
    "¶" (blank line) or "↵", so a word diff can neither drop nor merge
    them. HTML comment wrapping stays in gaps because it has no rendered
    layout. ``with_comment_gaps`` also returns the indices of those gaps.
    """
    # {{{ which rows are freely rewrappable prose
    rows = text.splitlines(keepends=True)
    starts = [0]
    for row in rows:
        starts.append(starts[-1] + len(row))
    comments, _, _, allowed = structural_rows(text, filetype)
    free = [
        flag and not re.match(
            r"[ \t]*(?:[-+*]|[0-9]+[.)])[ \t]|[ \t]*>", row,
        )
        for flag, row in zip(allowed, rows)
    ]
    # }}}
    words = list(re.finditer(r"\S+", text))
    lead = text[: words[0].start()] if words else text
    tokens = []
    comment = 0
    comment_gaps = set()
    for k, match in enumerate(words):
        end = words[k + 1].start() if k + 1 < len(words) else len(text)
        gap = text[match.end(): end]
        if k + 1 < len(words) and (with_comment_gaps or "\n" in gap):
            while (comment < len(comments)
                   and comments[comment][1] <= match.start()):
                comment += 1
            # Wrapping or indenting hidden comment text does not change its
            # layout, even when a continuation looks like a Markdown list.
            inside_comment = comment < len(comments) and (
                comments[comment][0] <= match.start()
                and words[k + 1].end() <= comments[comment][1]
            )
            if inside_comment and with_comment_gaps:
                comment_gaps.add(len(tokens))
            if "\n" in gap and not inside_comment:
                before = bisect_right(starts, match.start()) - 1
                after = bisect_right(starts, words[k + 1].start()) - 1
                if after - before > 1 or not (free[before] and free[after]):
                    tokens.append((match.group(), match.group(), ""))
                    tokens.append((
                        "¶" if after - before > 1 else "↵", gap, "",
                    ))
                    continue
        tokens.append((match.group(), match.group(), gap))
    if with_comment_gaps:
        return lead, tokens, comment_gaps
    return lead, tokens


def joined(pieces):
    """Text of tokens, without the gap after the last one."""
    return "".join(
        word + (gap if k + 1 < len(pieces) else "")
        for k, (_, word, gap) in enumerate(pieces)
    )


# also used by: tests/test_word_merge.py, which checks the gvim panes.
def conflict_views(text, *, with_sides=False):
    """Return the draft (conflicts replaced by base) and its conflict spans.

    The spans are (start, stop) character offsets of each conflict's base
    text within the draft.
    """
    draft = []
    spans = []
    sides = []
    length = 0
    state = None
    for line in text.splitlines(keepends=True):
        if state is None:
            if line.startswith("<<<<<<<"):
                state = "local"
                spans.append([length, length])
                sides.append(([], []))
            else:
                draft.append(line)
                length += len(line)
        elif state == "local":
            if line.startswith("|||||||"):
                state = "base"
            elif line.startswith("======="):
                raise ValueError(
                    "this conflict has no base (|||||||) section, so a"
                    " word-wise merge is impossible.\n"
                    "Turn on diff3-style conflicts with\n"
                    "    git config --global merge.conflictstyle diff3\n"
                    "and then recreate the markers in this file with\n"
                    "    git checkout --conflict=diff3 -- FILE"
                )
            else:
                sides[-1][0].append(line)
        elif state == "base":
            if line.startswith("======="):
                state = "remote"
                spans[-1][1] = length
            else:
                draft.append(line)
                length += len(line)
        elif line.startswith(">>>>>>>"):
            state = None
        else:
            sides[-1][1].append(line)
    if state is not None:
        raise ValueError("unterminated conflict block")
    result = "".join(draft), [tuple(span) for span in spans]
    if with_sides:
        return (*result, [tuple(map("".join, pair)) for pair in sides])
    return result


def alignment_keys(tokens, filetype):
    """Keep prose and quoted text in comments in distinct match domains."""
    keys = [t[0] for t in tokens]
    if filetype != "markdown":
        return keys
    text = "".join(word + gap for _, word, gap in tokens)
    if "<" not in text:
        return keys
    syntax = markdown_syntax(text)
    spans = list(syntax.comments)
    opened = {}
    for tag in syntax.html_tags:
        match = re.fullmatch(r"<(/?)([a-z]{2}com(?:-[\w-]+)?)\s*>",
                             tag[0], re.I)
        if match:
            name = match[2].lower()
            if not match[1]:
                opened[name] = tag.start()
            elif name in opened:
                spans.append((opened.pop(name), tag.end()))
    stop = offset = 0
    pending = iter(sorted(spans))
    span = next(pending, None)
    for i, (_, word, gap) in enumerate(tokens):
        while span is not None and span[0] <= offset:
            stop = max(stop, span[1])
            span = next(pending, None)
        if offset < stop and keys[i] not in BREAKS:
            keys[i] = "⟦comment⟧" + keys[i]
        offset += len(word) + len(gap)
    return keys


# also used by: tests/test_word_merge.py to distinguish deletion from moves.
def find_moves(old, new, seed=4, min_move=6, *, filetype="markdown",
               with_anchors=False, keys=None):
    """Return disjoint move spans and optionally the long stationary runs."""
    old_keys, new_keys = keys if keys is not None else (
        alignment_keys(old, filetype), alignment_keys(new, filetype),
    )
    # {{{ runs of seed-word sequences that occur once in each text
    counts = {}
    for which, seq in enumerate((old_keys, new_keys)):
        for i in range(len(seq) - seed + 1):
            entry = counts.setdefault(
                tuple(seq[i: i + seed]), [0, 0, 0, 0]
            )
            entry[which] += 1
            entry[2 + which] = i
    runs = []
    for i, j in sorted(
        (e[2], e[3]) for e in counts.values() if e[0] == e[1] == 1
    ):
        if runs and (i, j) == (runs[-1][0] + runs[-1][2] - seed + 1,
                               runs[-1][1] + runs[-1][2] - seed + 1):
            runs[-1][2] += 1
        else:
            runs.append([i, j, seed])
    # }}}
    # {{{ the heaviest chain of runs in order stays in place; headers
    #     rarely move, so runs holding one weigh much more
    best = []
    for k, (i, j, size) in enumerate(runs):
        weight = size + 100 * sum(
            bool(re.fullmatch(r"#{1,6}|\\(?:sub)*section\*?{.*", t[0]))
            for t in old[i: i + size]
        )
        choice = (weight, None)
        for p in range(k):
            pi, pj, psize = runs[p]
            # (neighbouring runs may share a few tokens, e.g. a
            # blank line)
            if (pi < i and pj < j and pi + psize < i + seed
                    and pj + psize < j + seed
                    and best[p][0] + weight > choice[0]):
                choice = (best[p][0] + weight, p)
        best.append(choice)
    in_place = set()
    k = max(range(len(runs)), key=lambda q: best[q][0], default=None)
    while k is not None:
        in_place.add(k)
        k = best[k][1]
    # }}}
    # {{{ chain moved runs whose sources and targets are both close
    chains = []
    for k, (i, j, size) in enumerate(runs):
        if k in in_place:
            continue
        for chain in reversed(chains):
            gaps = (i - chain[1], j - chain[3])
            if min(gaps) >= 0 and max(gaps) <= max(4, min(size,
                                                          chain[5])):
                chain[1:] = [i + size, chain[2], j + size,
                             chain[4] + size, size]
                break
        else:
            chains.append([i, i + size, j, j + size, size, size])
    # }}}
    # {{{ grow each chain over neighbouring runs of 2+ equal words,
    #     skipping up to 3 changed words a side, but never into text
    #     that stays in place
    fixed = [set(), set()]
    for k in in_place:
        i, j, size = runs[k]
        fixed[0].update(range(i, i + size))
        fixed[1].update(range(j, j + size))
    for chain in chains:
        for step in (-1, 1):
            while True:
                extension = (1, 0, 0)
                for skip_old, skip_new in product(range(4), repeat=2):
                    # first old/new indices past the skipped words
                    i = (chain[0] - 1 - skip_old if step < 0
                         else chain[1] + skip_old)
                    j = (chain[2] - 1 - skip_new if step < 0
                         else chain[3] + skip_new)
                    size = 0
                    while (0 <= i + step * size < len(old)
                           and 0 <= j + step * size < len(new)
                           and i + step * size not in fixed[0]
                           and j + step * size not in fixed[1]
                           and old_keys[i + step * size]
                           == new_keys[j + step * size]
                           and old[i + step * size][0] not in BREAKS):
                        size += 1
                    if size > extension[0]:
                        extension = (size, i, j)
                size, i, j = extension
                if size < 2:
                    break
                if step < 0:
                    chain[0] = i - size + 1
                    chain[2] = j - size + 1
                else:
                    chain[1] = i + size
                    chain[3] = j + size
                chain[4] += size
    # }}}
    # {{{ do not end a move on a scrap of a line (e.g. the "###" of
    #     the next header) past a meaningful line break
    for chain in chains:
        for k in range(chain[1] - 1,
                       max(chain[0], chain[1] - seed) - 1, -1):
            if old[k][0] in BREAKS:
                chain[3] -= chain[1] - k
                chain[4] -= chain[1] - k
                chain[1] = k
                break
        for k in range(chain[0], min(chain[1], chain[0] + seed)):
            if old[k][0] in BREAKS:
                chain[2] += k + 1 - chain[0]
                chain[4] -= k + 1 - chain[0]
                chain[0] = k + 1
                break
    # }}}
    # {{{ accept chains that are long, mostly matching, and that land
    #     away from where they came from: the target falls between
    #     two stretches of in-place text, and the source must lie
    #     outside the base text between them
    spans = []
    for a, b, c, d, matched, _ in sorted(chains, key=lambda q: -q[4]):
        low = max((runs[k][0] + runs[k][2] for k in in_place
                   if runs[k][1] + runs[k][2] <= c), default=0)
        high = min((runs[k][0] for k in in_place
                    if runs[k][1] >= d), default=len(old))
        if matched >= min_move and 2 * matched >= max(b - a, d - c) \
                and not (a <= high and b >= low) \
                and not any(a < s[1] and b > s[0]
                            or c < s[3] and d > s[2] for s in spans):
            spans.append((a, b, c, d))
    # }}}
    if filetype == "markdown":
        # {{{ pair whole headings which the line diff deletes and inserts
        # An unchanged heading can cross prose without crossing any other
        # heading. Keep it intact and outside the prose-length threshold.
        def headings(tokens):
            offsets = [0]
            for _, word, gap in tokens:
                offsets.append(offsets[-1] + len(word) + len(gap))
            text = "".join(word + gap for _, word, gap in tokens)
            syntax = markdown_syntax(text)
            protected = syntax.literal + syntax.comments + syntax.equations
            lines = text.splitlines(keepends=True)
            positions = {}
            offset = 0
            for row, line in enumerate(lines):
                match = re.match(r" {0,3}(#{1,6}[ \t]+\S.*)", line)
                if match and not any(a <= offset + match.start(1) < b
                                     for a, b in protected):
                    key = line.rstrip("\r\n")
                    positions[key] = None if key in positions else (
                        row, bisect_left(offsets, offset + match.start(1)),
                        bisect_left(offsets, offset + len(key)),
                    )
                offset += len(line)
            return lines, positions

        before, old_headings = headings(old)
        after, new_headings = headings(new)
        candidates = [
            (old_headings[h], new_headings[h]) for h in old_headings
            if old_headings[h] and new_headings.get(h)
        ]
        if candidates:
            removed, inserted = set(), set()
            for op, a, b, c, d in minimal_opcodes(before, after):
                if op != "equal":
                    removed.update(range(a, b))
                    inserted.update(range(c, d))
            for (i, a, b), (j, c, d) in candidates:
                if (i not in removed or j not in inserted
                        or old_keys[a] != new_keys[c]):
                    continue
                if any(x <= a < b <= y and u <= c < d <= v
                       for x, y, u, v in spans):
                    continue
                spans = [(x, y, u, v) for x, y, u, v in spans
                         if not (a < y and x < b or c < v and u < d)]
                spans.append((a, b, c, d))
        # }}}
    if with_anchors:
        return spans, [runs[k] for k in sorted(in_place)
                       if runs[k][2] >= 2 * seed]
    return spans


# also used by: tests/test_word_merge.py, which checks merges directly.
def merge_texts(
    base, local, remote, merged=None, filetype="markdown", seed=4,
    min_move=6, anchor=4, *, with_draft=False,
):
    """Merge local and remote edits of base, word by word.

    Moves come first, found separately for base→local and base→remote:
    runs of ``seed``-word sequences that occur once in each text are
    "in place" when they belong to the heaviest chain of runs in order,
    and "moved" otherwise.  Moved runs whose sources and targets are both
    close are chained, and a chain with at least ``min_move`` matching
    words, at least half of its length, is a move.  Each moved span is
    then replaced by a placeholder before the in-place word diff, so the
    moved text cannot confuse that alignment.

    Edits on one side are applied silently.  Edits that clash become
    ``[-base][L+local][R+remote]``, and bracket groups merge unless at
    least ``anchor`` consecutive words between them are unchanged.  When
    the other side edited moved text in place, or either end of a move
    lies in one of Git's conflicts (found from ``merged``, the file with
    conflict markers), its source is shown as ``[L →m00]`` and its
    target as ``[L m00→ text]`` (moves are numbered in hex), where text
    marks both sides' edits, e.g.
    ``[L-John][L+Bob]`` and ``[R-cheese][R+ham]``.
    With ``with_draft``, return the editable draft and the proposal.
    """
    base_lead, base_tokens, comment_gaps = tokenize(
        base, filetype, with_comment_gaps=True,
    )
    leads, tokens = zip((base_lead, base_tokens), tokenize(local, filetype),
                        tokenize(remote, filetype))
    tokens = list(tokens)
    tags = {1: "L", 2: "R"}

    def diff_hunks(old, new, side, new_lead, places, anchors=(), keys=None):
        """Hunks turning old into new, and the (base index, new index,
        token) triples left unchanged.

        places maps indices of old to base indices.  An equal run of
        fewer than ``anchor`` words between two changes that are both
        bigger than it is a chance match, and joins them.
        """
        changes = []
        pairs = []
        old_keys, new_keys = keys if keys is not None else (
            alignment_keys(old, filetype), alignment_keys(new, filetype),
        )
        # {{{ pin the selected in-order matches before diffing the gaps
        # A gap can contain a quotation of text already matched by an
        # anchor. Comparing only the gaps keeps that quotation from taking
        # the place of the retained passage.
        opcodes = []
        i = j = 0
        for a, c, n in (*anchors, (len(old), len(new), 0)):
            overlap = max(0, i - a, j - c)
            if overlap and overlap >= n:
                continue
            a, c, n = a + overlap, c + overlap, n - overlap
            opcodes.extend(
                (op, i + b, i + d, j + u, j + v)
                for op, b, d, u, v in minimal_opcodes(
                    old_keys[i:a], new_keys[j:c],
                )
            )
            i, j = a + n, c + n
            if n:
                opcodes.append(("equal", a, i, c, j))
        # }}}
        for operation, i1, i2, j1, j2 in opcodes:
            if operation == "equal":
                pairs += [(places[i], j, new[j])
                          for i, j in zip(range(i1, i2), range(j1, j2))]
                continue
            if changes:
                run = i1 - changes[-1][1]
                if run < anchor and min(
                    max(changes[-1][1] - changes[-1][0],
                        changes[-1][3] - changes[-1][2]),
                    max(i2 - i1, j2 - j1),
                ) > run and "¶" not in [
                    t[0] for t in old[changes[-1][1]: i1]
                ]:
                    changes[-1][1] = i2
                    changes[-1][3] = j2
                    continue
            changes.append([i1, i2, j1, j2])
        return [
            {
                "side": side, "start": places[i1], "stop": places[i2],
                "tokens": new[j1:j2],
                # the side's token in front, whose whitespace (or, for a
                # line break token, indentation) the hunk keeps
                "before": new[j1 - 1] if j1 else ("", "", new_lead),
            }
            for i1, i2, j1, j2 in changes
        ], pairs

    def attach(result, before):
        """Give the change that follows result the whitespace its side has
        in front of it (before: that side's preceding token), so text
        added at the end of a line stays on that line and a deleted line
        break does not glue words together."""
        if result[-1][0] == before[0]:
            result[-1] = before
        else:
            result[-1] = result[-1][:2] + (
                before[1] + before[2] if before[0] in BREAKS
                else before[2],
            )

    def apply(chosen, start, stop, result=None):
        """Append base[start:stop], with chosen hunks applied, to result."""
        result = [] if result is None else result
        position = start
        for hunk in sorted(chosen, key=lambda h: (h["start"], h["stop"])):
            result += tokens[0][position: hunk["start"]]
            if hunk["start"] and result and hunk["before"] is not None:
                attach(result, hunk["before"])
            result += hunk["tokens"]
            position = hunk["stop"]
        return result + tokens[0][position:stop]

    def one_side(hunks, side):
        return [h for h in hunks if h["side"] == side]

    def layout_only(hunk):
        return [t[0] for t in tokens[0][hunk["start"]:hunk["stop"]]
                if t[0] not in BREAKS] == [
            t[0] for t in hunk["tokens"] if t[0] not in BREAKS
        ]

    def render(start, stop, chosen, show_all):
        """Tokens of base[start:stop] merged with the chosen hunks.

        With show_all, word changes are bracketed inside moves. Layout
        changes are bracketed only when both sides change them differently.
        """
        # {{{ clusters of hunks with overlapping base ranges
        clusters = []
        for hunk in sorted(
            chosen, key=lambda h: (h["start"], h["stop"], h["side"])
        ):
            if clusters and (
                hunk["start"] < clusters[-1]["stop"]
                or hunk["start"] == hunk["stop"] == clusters[-1]["start"]
                == clusters[-1]["stop"]
            ):
                clusters[-1]["hunks"].append(hunk)
                clusters[-1]["stop"] = max(clusters[-1]["stop"],
                                           hunk["stop"])
            else:
                clusters.append({"start": hunk["start"],
                                 "stop": hunk["stop"], "hunks": [hunk]})
        # }}}
        # {{{ bracket clashes, then join brackets with too few anchors;
        #     move marks are never joined into other brackets
        groups = []
        for cluster in clusters:
            layout = [h for h in cluster["hunks"] if layout_only(h)]
            content = [h for h in cluster["hunks"] if not layout_only(h)]
            layout_sides = {h["side"] for h in layout}
            content_sides = {h["side"] for h in content}
            if content and len(layout_sides) == 1:
                # A layout change cannot compete with the other side's
                # removal or replacement of the surrounding text.
                cluster["hunks"] = [h for h in cluster["hunks"]
                                    if h in content
                                    or h["side"] in content_sides]
            cluster["barrier"] = not content or any(
                t[0].startswith("m→") or t[0] == "→m"
                for h in cluster["hunks"] for t in h["tokens"]
            )
            versions = [
                [t[0] for t in apply(
                    one_side(cluster["hunks"], side),
                    cluster["start"], cluster["stop"],
                )]
                for side in (1, 2)
            ]
            cluster["shown"] = (show_all and bool(content)) or (
                len({h["side"] for h in cluster["hunks"]}) == 2
                and versions[0] != versions[1]
            )
            back = None
            if cluster["shown"] and not cluster["barrier"]:
                for k in range(len(groups) - 1, -1, -1):
                    if groups[k]["barrier"]:
                        break
                    if groups[k]["shown"]:
                        back = k
                        break
            if back is not None:
                longest = 0
                position = groups[back]["stop"]
                for group in groups[back + 1:] + [cluster]:
                    longest = max(longest, group["start"] - position)
                    position = max(position, group["stop"])
                if longest < anchor:
                    groups[back:] = [{
                        "start": groups[back]["start"],
                        "stop": max(g["stop"] for g in groups[back:]
                                    + [cluster]),
                        "hunks": [h for g in groups[back:] + [cluster]
                                  for h in g["hunks"]],
                        "shown": True, "barrier": False,
                    }]
                    continue
            groups.append(cluster)
        # }}}
        result = []
        position = start
        for index, group in enumerate(groups):
            if not group["shown"]:
                result += tokens[0][position: group["start"]]
                position = group["stop"]
                side = 1 if any(h["side"] == 1 for h in group["hunks"]) \
                    else 2
                result = apply(
                    one_side(group["hunks"], side),
                    group["start"], group["stop"], result,
                )
                continue
            # {{{ [-base][L+local][R+remote], trimmed of shared ends, but
            #     widened until the square brackets inside every part
            #     balance (so dS and the highlighting find the right "]")
            sides = sorted({h["side"] for h in group["hunks"]})
            first, last = group["start"], group["stop"]
            limit = groups[index + 1]["start"] if index + 1 < len(groups) \
                else stop
            caps = [len(tokens[0])] * 2
            while True:
                versions = [tokens[0][first:last]] + [
                    apply(one_side(group["hunks"], side),
                          first, last)
                    for side in sides
                ]
                if len(sides) == 1:
                    labels = [tags[sides[0]] + "-", tags[sides[0]] + "+"]
                elif [t[0] for t in versions[1]] == [t[0] for t in
                                                     versions[2]]:
                    versions = versions[:2]
                    labels = ["-", "+"]
                else:
                    labels = ["-", "L+", "R+"]
                prefix = 0
                while prefix < caps[0] and all(
                    prefix < len(v) for v in versions
                ) and len({v[prefix][0] for v in versions}) == 1:
                    prefix += 1
                suffix = 0
                while suffix < caps[1] and all(
                    prefix + suffix < len(v) for v in versions
                ) and len({v[len(v) - 1 - suffix][0]
                           for v in versions}) == 1:
                    suffix += 1
                need = [False, False]
                for v in versions:
                    depth = lowest = 0
                    for character in joined(v[prefix: len(v) - suffix]):
                        if character == "[":
                            depth += 1
                        elif character == "]":
                            depth -= 1
                            lowest = min(lowest, depth)
                    need[0] |= lowest < 0
                    need[1] |= depth > lowest
                grown = False
                if need[0]:
                    if prefix:
                        caps[0] = prefix - 1
                        grown = True
                    elif first > position:
                        first -= 1
                        caps[0] = 0
                        grown = True
                if need[1]:
                    if suffix:
                        caps[1] = suffix - 1
                        grown = True
                    elif last < limit:
                        last += 1
                        caps[1] = 0
                        grown = True
                if not grown:
                    break
            result += tokens[0][position:first]
            position = last
            # clashing insertions keep the base's whitespace after them,
            # and take their side's in front of them, as apply does
            trailing = None
            if first == last and result and \
                    group["hunks"][0]["before"] is not None:
                trailing = result[-1][2]
                attach(result, group["hunks"][0]["before"])
            cores = [
                (label, v[prefix: len(v) - suffix])
                for label, v in zip(labels, versions)
                if len(v) > prefix + suffix
            ]
            parts = [(label, joined(core), core[-1])
                     for label, core in cores]
            # {{{ when one side only touched up the base text that the
            #     other side rewrote, show the base once, with the light
            #     edits inline, instead of repeating it
            low = first + prefix
            high = last - suffix
            if labels == ["-", "L+", "R+"] and high - low >= 2 * anchor:
                kept = {}
                for side in (1, 2):
                    mine = one_side(group["hunks"], side)
                    if all(low <= h["start"] and h["stop"] <= high
                           for h in mine):
                        kept[side] = 1 - sum(
                            h["stop"] - h["start"] for h in mine
                        ) / (high - low)
                for side, other in ((1, 2), (2, 1)):
                    if kept.get(side, 0) >= 0.5 > kept.get(other, 0):
                        core = dict(cores).get(tags[other] + "+")
                        parts = [
                            (tags[other] + "-", joined(render(
                                low, high,
                                one_side(group["hunks"], side),
                                True,
                            )), tokens[0][high - 1]),
                        ]
                        if core:
                            parts.append((tags[other] + "+", joined(core),
                                          core[-1]))
            # }}}
            result += versions[0][:prefix]
            text = ""
            for k, (label, body, last) in enumerate(parts):
                text += "[" + label + body + "]"
                # a multi-line part that ended a line puts the next part
                # on a new line
                if k + 1 < len(parts) and "\n" in body \
                        and "\n" in last[1] + last[2]:
                    text += "\n"
            result.append((
                "[", text,
                parts[0][2][2] if trailing is None else trailing,
            ))
            result += versions[0][len(versions[0]) - suffix:]
            # }}}
        return result + tokens[0][position:stop]

    # {{{ Git's conflicts, as base token ranges
    zones = []
    draft = base
    applied = {}
    match_keys = [alignment_keys(seq, filetype) for seq in tokens]
    if merged is not None:
        draft, conflicts, arms = conflict_views(merged, with_sides=True)
        draft_lead, draft_tokens = tokenize(draft, filetype)
        offsets = []
        position = len(draft_lead)
        for _, word, gap in draft_tokens:
            offsets.append(position)
            position += len(word) + len(gap)
        offsets.append(position)
        draft_keys = alignment_keys(draft_tokens, filetype)
        side_keys = {side: [t[0] for t in tokens[side]] for side in (1, 2)}
        mapped = {}
        for operation, i1, i2, j1, j2 in minimal_opcodes(
            match_keys[0], draft_keys
        ):
            if operation == "equal":
                mapped.update(zip(range(j1, j2), range(i1, i2)))
        for begin, end in conflicts:
            first = bisect_right(offsets, begin - 1)
            last = bisect_right(offsets, end - 1)
            inside = [mapped[j] for j in range(first, last) if j in mapped]
            if inside:
                zones.append((min(inside), max(inside) + 1))
            else:
                before = [mapped[j] for j in range(first) if j in mapped]
                zones.append((max(before, default=-1) + 1,) * 2)

        def occurrences(haystack, words):
            for start, key in enumerate(haystack):
                if key == words[0] and (
                    haystack[start:start + len(words)] == words
                ):
                    yield start

        def draft_occurrences(words):
            for start in occurrences(draft_keys, words):
                stop = start + len(words)
                end = offsets[stop - 1] + len(draft_tokens[stop - 1][1])
                yield offsets[start], end, offsets[stop]
    # }}}
    hunks = []
    moves = []
    pairs = {}
    for side in (1, 2):
        old, new = tokens[0], tokens[side]
        spans, stationary = find_moves(
            old, new, seed, min_move, filetype=filetype, with_anchors=True,
            keys=(match_keys[0], match_keys[side]),
        )
        if merged is not None and conflicts:
            # {{{ distinguish applied moves from similar new passages
            # Confirm both locations in Git's draft rather than inferring
            # the destination from the base-coordinate insertion hunk.
            # The moving side's conflict arm tells us if the original is
            # still there, even when a few of its words were edited.
            side_keys = match_keys[side]
            arm_keys = [[t[0] for t in tokenize(pair[side - 1], filetype)[1]]
                        for pair in arms]
            rejected = set()
            for a, b, c, d in spans:
                original = match_keys[0][a:b]
                restored = [
                    (k, start, end, min(stop, hi))
                    for start, end, stop in draft_occurrences(original)
                    for k, (lo, hi) in enumerate(conflicts)
                    if lo <= start < end <= hi
                ]
                if len(restored) != 1 or sum(
                    not any(x < hi and y > lo for lo, hi in conflicts)
                    for x, y, _ in draft_occurrences(side_keys[c:d])
                ) != 1:
                    continue
                zone, start, end, stop = restored[0]
                arm = arm_keys[zone]
                if any(i < c or i + len(original) > d
                       for i in occurrences(side_keys, original)) or sum(
                    j - i for op, i, j, _, _ in minimal_opcodes(
                        [t[0] for t in old[a:b]], arm,
                    )
                    if op == "equal"
                ) >= max(seed, (len(original) + 1) // 2):
                    rejected.add((a, b, c, d))
                    continue
                lo, hi = conflicts[zone]
                # A move with an edited ending may stop before its last
                # word. Clear that line fragment if the moving side removed
                # the entire, otherwise empty, conflict arm.
                tail = draft[end:hi]
                if not arm and not draft[lo:start].strip() and (
                    tail.split("\n", 1)[0].strip() == tail.strip()
                ):
                    stop = hi
                applied[side, a] = zone, start, stop
            spans = [span for span in spans if span not in rejected]
            # }}}
        # {{{ diff what is left, with each moved span as a placeholder
        old_cut, places = [], []
        new_cut, new_places = [], []
        position = 0
        for a, b, c, d in sorted(spans):
            old_cut += old[position:a] + [(f"⟦m{side}.{a}⟧", "", "")]
            places += range(position, a + 1)
            position = b
        old_cut += old[position:]
        places += list(range(position, len(old) + 1))
        position = 0
        for a, b, c, d in sorted(spans, key=lambda s: s[2]):
            new_cut += new[position:c]
            new_cut.append((f"⟦t{side}.{a}⟧", "", new[d - 1][2]))
            new_places += range(position, c + 1)
            position = d
        new_cut += new[position:]
        new_places += range(position, len(new))
        # Exact heading moves can supersede part of an in-place run.
        # Only translate anchors that survived masking on both sides.
        old_indices = {j: i for i, j in enumerate(places[:-1])
                       if old_cut[i][0] == old[j][0]}
        new_indices = {j: i for i, j in enumerate(new_places)
                       if new_cut[i][0] == new[j][0]}
        anchors = [(i, j, n) for a, c, n in stationary
                   if (i := old_indices.get(a)) is not None
                   and (j := new_indices.get(c)) is not None
                   and old_indices.get(a + n - 1) == i + n - 1
                   and new_indices.get(c + n - 1) == j + n - 1]
        cut_keys = (
            [match_keys[0][j] if old_indices.get(j) == i else old_cut[i][0]
             for i, j in enumerate(places[:-1])],
            [match_keys[side][j] if new_indices.get(j) == i else new_cut[i][0]
             for i, j in enumerate(new_places)],
        )
        found, pairs[side] = diff_hunks(old_cut, new_cut, side,
                                        leads[side], places, anchors, cut_keys)
        hunks += found
        moves += [
            {"side": side, "a": a, "b": b, "chunk": new[c:d],
             "target": f"⟦t{side}.{a}⟧"}
            for a, b, c, d in spans
        ]
        # }}}
    # {{{ unchanged words take whitespace that either side changed (as git
    #     does for rewrapped lines), preferring local's
    merged_base = list(tokens[0])
    for side in (2, 1):
        following = {(i, j) for i, j, _ in pairs[side]}
        for i, j, token in pairs[side]:
            # only where the next word also matches, so the whitespace
            # sits between the same two words
            if i not in comment_gaps and token != tokens[0][i] \
                    and (i + 1, j + 1) in following:
                merged_base[i] = token
    tokens[0] = merged_base
    # }}}
    # {{{ show a move, with the mover's edits and the other side's
    #     in-place edits, when the other side edited it or it touches a
    #     conflict
    targets = {key: h for h in hunks for key, _, _ in h["tokens"]
               if key.startswith("⟦t")}
    destinations = {}
    for move in moves:
        destinations.setdefault((move["a"], move["b"]), set()).add(
            targets[move["target"]]["start"],
        )
    competing_spans = {span for span, locations in destinations.items()
                       if len(locations) > 1}
    for move in moves:
        a, b = move["a"], move["b"]
        target = targets[move["target"]]
        competing = (a, b) in competing_spans
        # (hunks holding the other side's own moves stay where they are)
        inside = [
            h for h in hunks
            if h["side"] != move["side"] and a <= h["start"]
            and h["stop"] <= b and (h["start"] < h["stop"]
                                    or a < h["start"] < b)
            and not any(t[0].startswith("⟦") for t in h["tokens"])
            and not any(m["side"] == h["side"] and h["start"] <= m["a"]
                        and m["b"] <= h["stop"] for m in moves)
        ]
        ends = [
            {k for k, (z0, z1) in enumerate(zones)
             if (a < z1 and b > z0) or (z0 == z1 and a <= z0 <= b)},
            {k for k, (z0, z1) in enumerate(zones)
             if target["start"] <= z1 and target["stop"] >= z0},
        ]
        if competing:
            # Let the editor choose between the two destinations. Keep
            # both moves visible and keep the source if it was conflicted.
            applied.pop((move["side"], a), None)
        elif (move["side"], a) in applied:
            ends = [{applied[move["side"], a][0]}, set()]
        # Prose within one conflict is already shown by that conflict. Keep
        # a complete heading paired even when both ends touch the same hunk.
        if not competing and (not (inside or ends[0] | ends[1]) or (
            ends[0] and ends[0] == ends[1] and not (
                filetype == "markdown"
                and re.fullmatch(
                    r"#{1,6}[ \t]+\S[^\n]*", joined(move["chunk"]),
                )
            )
        )):
            continue
        move["text"] = joined(render(
            a, b,
            diff_hunks(tokens[0][a:b], move["chunk"], move["side"], "",
                       list(range(a, b + 1)))[0] + inside,
            True,
        ))
        # first appearance: the source, or the target (several targets
        # can share one hunk, so their order within it counts too)
        move["where"] = (a, 0) if a < target["start"] else (
            target["start"],
            [t[0] for t in target["tokens"]].index(move["target"]),
        )
        hunks = [h for h in hunks if not any(h is x for x in inside)]
    # number the shown moves in hex, in the order they first appear, so
    # gvim can jump between the two ends with *
    for number, move in enumerate(sorted(
        (m for m in moves if "text" in m), key=lambda m: m["where"]
    )):
        move["tag"] = f"{tags[move['side']]} m{number:02x}"
    # }}}
    # {{{ put moved text (or its marks) in place of the placeholders, and
    #     split hunks so what they insert comes before what they delete
    pieces = []
    for hunk in hunks:
        expanded = []
        split = False
        for token in hunk["tokens"]:
            move = next((m for m in moves if m["target"] == token[0]), None)
            if move is None:
                expanded.append(token)
            elif "text" in move:
                expanded.append(("→m", "[" + move["tag"] + "→ "
                                 + move["text"] + "]", token[2]))
                split = True
            else:
                expanded += move["chunk"]
        sources = sorted(
            (m for m in moves if m["side"] == hunk["side"]
             and hunk["start"] <= m["a"] and m["b"] <= hunk["stop"]),
            key=lambda m: m["a"],
        )
        if not (split or sources):
            pieces.append(dict(hunk, tokens=expanded))
            continue
        parts = []
        if expanded:
            # inserted inside the other side's change: put it in front
            position = hunk["start"]
            moved = True
            while moved:
                moved = False
                for other in hunks:
                    if other["side"] != hunk["side"] and \
                            other["start"] < position < other["stop"]:
                        position = other["start"]
                        moved = True
            parts.append(dict(hunk, start=position, stop=position,
                              tokens=expanded))
        position = hunk["start"]
        for move in sources:
            if position < move["a"]:
                stop = move["a"]
                # line breaks next to a shown move mark stay, so the mark
                # keeps the base's layout
                while "text" in move and stop > position \
                        and tokens[0][stop - 1][0] in BREAKS:
                    stop -= 1
                parts.append(dict(hunk, start=position, stop=stop,
                                  tokens=[]))
            parts.append(dict(
                hunk, start=move["a"], stop=move["b"],
                tokens=[(
                    "m→" + (move["tag"] if (move["a"], move["b"])
                            in competing_spans
                            else ""),
                    "[" + move["tag"].replace(" m", " →m") + "]",
                    tokens[0][move["b"] - 1][2],
                )] if "text" in move else [],
            ))
            position = move["b"]
            while "text" in move and position < hunk["stop"] \
                    and tokens[0][position][0] in BREAKS:
                position += 1
        if position < hunk["stop"]:
            parts.append(dict(hunk, start=position, tokens=[]))
        # only the first part starts where the side's token in front of
        # the hunk was, and a move mark keeps the base's line layout
        for k, part in enumerate(parts):
            if k or part["start"] != hunk["start"] or any(
                t[0].startswith("m→") for t in part["tokens"]
            ):
                part["before"] = None
        pieces += parts
    # }}}
    proposal = leads[0] + "".join(
        word + gap for _, word, gap in render(
            0, len(tokens[0]), pieces, False
        )
    )
    if merged is None:
        return (draft, proposal) if with_draft else proposal
    # {{{ align the completed merge against the left-pane draft. Keep merge
    #     labels as boundary tokens so their words remain visible to Git's
    #     word matcher, then restore each label after whitespace alignment.
    placeholders = {}

    def mask(text):
        output = []
        position = 0
        while match := re.search(
            r"\[(?:[LR]?[-+]|[LR] m[0-9a-f]+→ |[LR] →m[0-9a-f]+)",
            text[position:],
        ):
            start = position + match.start()
            label_stop = position + match.end()
            depth = 1
            end = label_stop
            while depth and end < len(text):
                depth += (text[end] == "[") - (text[end] == "]")
                end += 1
            if depth:
                break
            start_token = f"PydifftMergeStart{len(placeholders)}Token"
            placeholders[start_token] = text[start:label_stop]
            end_token = f"PydifftMergeEnd{len(placeholders)}Token"
            placeholders[end_token] = "]"
            output.extend((
                text[position:start], start_token,
                mask(text[label_stop:end - 1]), end_token,
            ))
            position = end
        output.append(text[position:])
        return "".join(output)

    if applied:
        chunks = []
        position = 0
        for start, stop in sorted((a, b) for _, a, b in applied.values()):
            if start > position:
                chunks.append(draft[position:start])
            position = max(position, stop)
        chunks.append(draft[position:])
        draft = "".join(chunks)
    current = mask(proposal)
    aligned = []
    position = 0
    for result in align_line_breaks(
        draft, current, filetype, width=None, preserve_reference_lines=True,
    ):
        aligned.extend((current[position:result["start"]], result["aligned"]))
        position = result["stop"]
    aligned.append(current[position:])
    current = "".join(aligned)
    for placeholder, marker in placeholders.items():
        current = current.replace(placeholder, marker)
    return (draft, current) if with_draft else current
    # }}}


# {{{ highlight and remove the brackets around merge markers
MARKER_SCRIPT = r"""scriptencoding utf-8
" a merge tag: [L+ [R- [+ [- [L m00→  or [L →m00
if !exists('s:tag')
  let s:tag = '\[\%([LR]\=[-+]\|[LR] m\x\+→ \|[LR] →m\x\+\)'
endif

function! s:Closing(tag) abort
  if exists('*s:TrackedClose')
    let closing = s:TrackedClose(a:tag)
    if closing[0] > 0 || a:tag ==# '['
      return closing
    endif
  endif
  " searchpair counts nested brackets and, unlike %, ignores quotes
  return searchpairpos('\[', '', '\]', 'nW') + [1]
endfunction

" highlight every tag and the "]" that closes it, black on red
function! s:Mark() abort
  for id in get(w:, 'merge_marks', [])
    silent! call matchdelete(id)
  endfor
  let w:merge_marks = []
  let here = getcurpos()
  call cursor(1, 1)
  let flags = 'cW'
  while search(s:tag, flags) > 0
    let flags = 'W'
    let [l1, c1] = [line('.'), col('.')]
    let tag = matchstr(strpart(getline(l1), c1 - 1), '^' . s:tag)
    let [l2, c2, width] = s:Closing(tag)
    if l2 > 0
      call add(w:merge_marks, matchaddpos('MergeMarker',
            \ [[l1, c1, len(tag)], [l2, c2, width]], 20))
    endif
  endwhile
  call setpos('.', here)
endfunction

" dS: like a surround delete, but also drops the tag
function! s:DeleteMergeMarker() abort
  let here = getcurpos()
  let flags = 'bcW'
  while search(s:tag, flags) > 0
    let flags = 'bW'
    let [l1, c1] = [line('.'), col('.')]
    let tag = matchstr(strpart(getline(l1), c1 - 1), '^' . s:tag)
    let [l2, c2, width] = s:Closing(tag)
    " the nearest tag whose bracket encloses the cursor
    if l2 > here[1] || (l2 == here[1] && c2 + width > here[2])
      " Delete in place so other markers' text properties can follow.
      call cursor(l2, c2)
      let chars = strchars(strpart(getline(l2), c2 - 1, width))
      execute 'normal! "_' . chars . 'x'
      call cursor(l1, c1)
      execute 'normal! "_' . strchars(tag) . 'x'
      call s:Mark()
      return
    endif
  endwhile
  call setpos('.', here)
  echo 'no merge marker around the cursor'
endfunction

highlight MergeMarker guifg=black guibg=red ctermfg=black ctermbg=red
augroup pydifft_wmerge
  autocmd!
  autocmd ColorScheme * highlight MergeMarker
        \ guifg=black guibg=red ctermfg=black ctermbg=red
  windo autocmd TextChanged,TextChangedI <buffer> call s:Mark()
augroup END
windo call s:Mark()
windo nnoremap <buffer> <silent> dS :call <SID>DeleteMergeMarker()<CR>
1wincmd w
"""
# }}}


@register_command(
    "word-wise merge of git conflicts, resolved in gvim -d",
    description=(
        "Word-wise merge of diff3-style git conflicts.\n\n"
        "For each FILE (default: every unmerged file), opens gvim -d with a\n"
        "draft on the left, where every conflict is replaced by its base\n"
        "text except for moves Git already applied outside conflicts, and\n"
        "on the right a word-level merge of git's base, local\n"
        "and remote versions. Clashing edits are shown as\n"
        "[-base][L+local][R+remote]. Text that one side moved while the\n"
        "other edited it is shown as [L →m00] where it came from and\n"
        "[L m00→ text] where it went (moves are numbered in hex), with\n"
        "both sides' edits marked inside\n"
        "(e.g. [L-John][L+Bob]) -- possibly outside git's conflicts.\n"
        "In these windows, dS removes the marker around the cursor,\n"
        "including its tag (e.g. [L+Mark] -> Mark).\n"
        "Edit the left side and save it to resolve: the file is then\n"
        "overwritten with the draft and staged with git add. If the draft\n"
        "is left unchanged, the file stays conflicted.\n"
        "Requires: git config merge.conflictstyle diff3 (or zdiff3).\n"
        "pydifft --add_to_git wmerge installs git wmerge and\n"
        "git mergetool -t pydifft."
    ),
)
def wmerge(arguments):
    filenames = list(arguments)
    if not filenames:
        top = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        filenames = [
            str(Path(top) / name)
            for name in subprocess.run(
                ["git", "diff", "--name-only", "--diff-filter=U"],
                capture_output=True, text=True, check=True,
            ).stdout.splitlines()
        ]
        if not filenames:
            print("no conflicted files")
            return
    unresolved = []
    for filename in filenames:
        path = Path(filename)
        with open(path, encoding="utf-8", newline="") as fp:
            text = fp.read()
        # {{{ base, local and remote from git's index stages 1-3
        stages = []
        for number in (1, 2, 3):
            shown = subprocess.run(
                ["git", "show", f":{number}:./{path.name}"],
                cwd=path.parent, capture_output=True,
            )
            if shown.returncode and number > 1:
                raise SystemExit(
                    f"wmerge: {filename} is not an unmerged file in git: "
                    + shown.stderr.decode(errors="replace").strip()
                )
            stages.append(
                "" if shown.returncode
                else shown.stdout.decode("utf-8")
            )
        # }}}
        try:
            draft, proposal = merge_texts(
                *stages, merged=text,
                filetype="latex" if path.suffix == ".tex" else "markdown",
                with_draft=True,
            )
        except ValueError as exc:
            raise SystemExit(
                f"wmerge: {filename}: "
                + str(exc).replace("FILE", filename)
            ) from None
        with tempfile.TemporaryDirectory(prefix="pydifft-wmerge-") as tmp:
            draft_path = Path(tmp) / ("draft_" + path.name)
            merged_path = Path(tmp) / ("merged_" + path.name)
            script_path = Path(tmp) / "wmerge.vim"
            for target, content in (
                (draft_path, draft),
                (merged_path, proposal),
                (script_path, MARKER_SCRIPT),
            ):
                with open(target, "w", encoding="utf-8", newline="") as fp:
                    fp.write(content)
            subprocess.run([
                "gvim", "-d", "-f", "-S", str(script_path),
                str(draft_path), str(merged_path),
            ])
            with open(draft_path, encoding="utf-8", newline="") as fp:
                edited = fp.read()
        if edited == draft:
            print(f"{filename}: draft unchanged, left unresolved")
            unresolved.append(filename)
            continue
        leftovers = [
            marker
            for marker in ("[L+", "[R+", "[L-", "[R-", "[-", "[+", "→",
                           "<<<<<<<", ">>>>>>>")
            if marker in edited and marker not in draft
        ]
        if leftovers:
            print(
                f"{filename}: warning, resolution still contains "
                + ", ".join(leftovers)
            )
        with open(path, "w", encoding="utf-8", newline="") as fp:
            fp.write(edited)
        subprocess.run(["git", "add", "--", str(path)], check=True)
        print(f"{filename}: resolved and staged")
    if unresolved:
        raise SystemExit(1)
