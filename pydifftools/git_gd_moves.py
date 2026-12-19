"""Git difftool helper for editable, move-annotated GVim previews."""

from codecs import BOM_UTF8
import fcntl
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from .line_alignment import minimal_opcodes
from .match_spaces import match_text
from .match_spaces import run as wmatch
from .word_merge import BREAKS, MARKER_SCRIPT, find_moves, tokenize


def render_insertions(text, insertions):
    """Insert markup and locate its Vim text properties in UTF-8 columns."""
    draft = []
    properties = []
    position = 0
    line = column = 1
    for offset, _, parts in sorted(insertions):
        for chunk, prop in [(text[position:offset], None), *parts]:
            if prop is not None:
                properties.append((*prop, line, column,
                                   len(chunk.encode("utf-8"))))
            draft.append(chunk)
            lines = chunk.count("\n")
            if lines:
                line += lines
                column = 1 + len(chunk.rsplit("\n", 1)[-1].encode("utf-8"))
            else:
                column += len(chunk.encode("utf-8"))
        position = offset
    draft.append(text[position:])
    return "".join(draft), properties


# also used by: tests/test_git_gd_moves.py.
def annotate_moves(base, current, filetype):
    """Show the original at both ends on the left and mark the new text."""
    old_lead, old = tokenize(base, filetype)
    new_lead, new = tokenize(current, filetype)
    moves = find_moves(old, new, filetype=filetype)
    if not moves:
        return (base, []), (current, []), {}

    def offsets(lead, tokens):
        bounds = [len(lead)]
        for _, word, gap in tokens:
            bounds.append(bounds[-1] + len(word) + len(gap))
        return bounds

    def project(here, there, spans):
        # {{{ Locate the moved spans in the other pane by aligning stationary
        # text. A placeholder on this side identifies each move's opcode;
        # the corresponding span is removed on the other side.
        here_keys = []
        placeholders = {}
        position = 0
        for start, stop, _, _ in sorted(spans):
            here_keys.extend(token[0] for token in here[position:start])
            placeholders[len(here_keys)] = start
            here_keys.append(f"⟦pydifft-move-{start}⟧")
            position = stop
        here_keys.extend(token[0] for token in here[position:])
        retained = []
        position = 0
        for _, _, start, stop in sorted(spans, key=lambda move: move[2]):
            retained.extend(range(position, start))
            position = stop
        retained.extend(range(position, len(there)))
        return {
            placeholders[index]: retained[j] if j < len(retained)
            else len(there)
            for _, i, stop, j, _ in minimal_opcodes(
                here_keys, [there[k][0] for k in retained],
            )
            for index in range(i, stop) if index in placeholders
        }
        # }}}

    old_offsets = offsets(old_lead, old)
    new_offsets = offsets(new_lead, new)
    sources = project(old, new, moves)
    targets = project(new, old, [(c, d, a, b) for a, b, c, d in moves])
    source_starts = {b: a for a, b, _, _ in moves}
    left = []
    right = []
    balanced = {}
    reserved = {
        int(match[1], 16) for text in (base, current)
        for match in re.finditer(r"(?:\[(?:→)?m|→m)([0-9a-f]+)", text)
    }
    number = 0
    for a, b, c, d in sorted(
        moves, key=lambda move: (
            min(sources[move[0]], move[2]), sources[move[0]], *move[2:],
        ),
    ):
        while number in reserved:
            number += 1
        old_end = old_offsets[b] - len(old[b - 1][2])
        new_end = new_offsets[d] - len(new[d - 1][2])
        old_text = base[old_offsets[a]:old_end]
        new_text = current[new_offsets[c]:new_end]
        source = new_offsets[sources[a]]
        if sources[a] == len(new):
            source -= len(new[-1][2])
        slot = targets[c]

        # {{{ Place the duplicate beside the matching in-place text, with
        # the destination's whitespace on whichever side needs a separator.
        # A move landing just before another move's source must appear
        # before that source on the left too, even though it was masked
        # out when we projected the destination.
        while slot in source_starts and sources[source_starts[slot]] >= d:
            slot = source_starts[slot]
        destination = old_offsets[slot]
        before = after = ""
        if slot == len(old) or old[slot][0] in BREAKS:
            if slot == len(old):
                destination -= len(old[-1][2])
            before = (new[c - 1][1] if new[c - 1][0] in BREAKS
                      else new[c - 1][2]) if c else new_lead
        else:
            after = (new[d][1] if d < len(new) and new[d][0] in BREAKS
                     else new[d - 1][2])
        # }}}

        start_prop = ("Start", 2 * number + 2)
        source_prop = ("End", 2 * number + 2)
        dest_prop = ("End", 2 * number + 1)
        tag = f"[m{number:02x}→ "
        matched = match_text(new_text, old_text, filetype)
        left.extend((
            (old_offsets[a], (2, number), [("[", start_prop)]),
            (old_end, (0, number), [(f" →m{number:02x}]", source_prop)]),
            (destination, (1, c), [
                (before + tag + matched, None),
                ("]", dest_prop), (after, None),
            ]),
        ))
        right.extend((
            (source, (1, number), [(f"[→m{number:02x}]", None)]),
            (new_offsets[c], (2, number), [(tag, None)]),
            (new_end, (0, number), [("]", dest_prop)]),
        ))
        depth = 0
        for bracket in re.finditer(r"[\[\]]", new_text):
            depth += 1 if bracket[0] == "[" else -1
            if depth < 0:
                break
        balanced[number] = depth == 0
        number += 1

    return (
        render_insertions(base, left), render_insertions(current, right),
        balanced,
    )


# also used by: tests/test_git_gd_moves.py.
def strip_markers(edited, properties, balanced):
    """Strip generated tags and their closings from the saved right pane."""
    if not balanced:
        return edited
    # Vim records UTF-8 byte columns, one-based and relative to each line.
    line_starts = [
        len(BOM_UTF8) if edited.startswith(BOM_UTF8) else 0,
        *(m.end() for m in re.finditer(b"\n", edited)),
    ]
    closings = {
        (prop["id"] - 1) // 2: line_starts[prop["lnum"] - 1] + prop["col"] - 1
        for prop in properties
        if prop["length"] == 1 and prop["lnum"] <= len(line_starts)
    }
    ranges = []
    for tag in re.finditer(rb"\[(?:m([0-9a-f]+)\xe2\x86\x92 |"
                           rb"\xe2\x86\x92m([0-9a-f]+)\])", edited):
        number = int(tag[1] or tag[2], 16)
        if number not in balanced:
            continue
        ranges.append(tag.span())
        if tag[2]:
            continue
        closing = closings.get(number, -1)
        if closing < tag.end() or edited[closing:closing + 1] != b"]":
            if not balanced[number]:
                raise ValueError("lost the closing bracket of a move marker")
            # A line operation can discard a text property. Match ordinary
            # nested brackets for a destination that started out balanced.
            depth = 1
            for bracket in re.finditer(rb"[\[\]]", edited[tag.end():]):
                depth += 1 if bracket[0] == b"[" else -1
                if not depth:
                    closing = tag.end() + bracket.start()
                    break
            else:
                raise ValueError("unclosed move marker")
        ranges.append((closing, closing + 1))
    view = memoryview(edited)
    pieces = []
    position = 0
    for start, stop in sorted(ranges):
        if start > position:
            pieces.append(view[position:start])
        position = max(position, stop)
    pieces.append(view[position:])
    return b"".join(pieces)


def render(tmp, current):
    """Write both annotated panes and the Vim properties that mark them."""
    state = json.loads((tmp / "state.json").read_text())
    new_name = Path(state["new_path"]).name
    left = tmp / ("old_" + new_name)
    right = tmp / "new" / new_name
    base = (tmp / "base").read_bytes()
    left.write_bytes(base)
    right.write_bytes(current)
    wmatch([str(right), str(left)])
    (left_text, left_props), (right_text, right_props), balanced = (
        annotate_moves(
            left.read_bytes().decode("utf-8-sig"),
            current.decode("utf-8-sig"),
            "latex" if new_name.endswith(".tex") else "markdown",
        )
    )
    left.write_bytes((BOM_UTF8 if base.startswith(BOM_UTF8) else b"")
                     + left_text.encode("utf-8"))
    preview = (BOM_UTF8 if current.startswith(BOM_UTF8) else b"") + (
        right_text.encode("utf-8")
    )
    right.write_bytes(preview)
    (tmp / "current").write_bytes(current)
    (tmp / "preview").write_bytes(preview)
    (tmp / "move-positions.json").unlink(missing_ok=True)
    state["balanced"] = {str(n): flag for n, flag in balanced.items()}
    state["generation"] = state.get("generation", 0) + 1
    (tmp / "state.json").write_text(json.dumps(state))
    # {{{ Remember exact source and destination delimiters separately
    # from the prose. Vim updates the properties as either pane is edited.
    ids = (r"\%(" + r"\|".join(f"{n:02x}" for n in balanced) + r"\)"
           if balanced else r"\%^")
    (tmp / "move-props.vim").write_text(
        "scriptencoding utf-8\n"
        + "".join(
            f"{pane}wincmd w\nsetlocal nofixendofline\n"
            "call prop_clear(1, line('$'))\n"
            + "".join(
                f"call prop_add({line}, {column}, "
                f"{{'type': 'PydifftMove{kind}', 'id': {id_}, "
                f"'length': {width}}})\n"
                for kind, id_, line, column, width in properties
            )
            for pane, properties in ((1, left_props), (2, right_props))
        )
        + "let g:pydifft_move_tag = "
        f"'\\[\\%(m{ids}→ \\|→m{ids}\\ze\\]\\|\\)'\n"
        + "2wincmd w\n",
        encoding="utf-8",
    )
    # }}}
    # Vim polls this file, so write it last, once everything else is ready.
    (tmp / "generation").write_text(str(state["generation"]))


def write_back(tmp, generation=None):
    """Copy saved right-pane edits, without move markers, to the new file.

    GENERATION is the rendering the saved buffer was based on; edits to an
    older rendering go to a recovery file rather than over newer text.
    Returns True when the new file now holds different text."""
    state = json.loads((tmp / "state.json").read_text())
    new_path = Path(state["new_path"])
    right = tmp / "new" / new_path.name
    edited = right.read_bytes()
    preview = (tmp / "preview").read_bytes()
    if edited == preview:
        return False
    current = (tmp / "current").read_bytes()
    positions = tmp / "move-positions.json"
    try:
        if generation not in (None, state["generation"]):
            raise ValueError(
                "the file changed on disk after GVim last reloaded this pane"
            )
        edited = strip_markers(
            edited, json.loads(positions.read_bytes())
            if positions.exists() else [],
            {int(n): flag for n, flag in state["balanced"].items()},
        )
        if edited == current:
            return False
        if new_path.read_bytes() != current:
            raise ValueError("new file changed while GVim was open")
        new_path.write_bytes(edited)
    except (OSError, ValueError) as exc:
        with tempfile.NamedTemporaryFile(
            prefix="pydifft-gd-edited-", suffix=new_path.suffix,
            delete=False,
        ) as recovery:
            recovery.write(edited)
        # The edits are safe in the recovery file; let the pane resync.
        right.write_bytes(preview)
        raise SystemExit(
            f"gd: {new_path}: {exc}. Saved your edits in {recovery.name}"
        ) from None
    (tmp / "current").write_bytes(edited)
    return True


# also used by: the private Git difftool command via python -m, and by the
# Vim script below, which runs --refresh each time the right pane is saved.
def main():
    if sys.argv[1:2] == ["--refresh"]:
        tmp = Path(sys.argv[2])
        with (tmp / "lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if write_back(tmp, int(sys.argv[3])):
                render(tmp, (tmp / "current").read_bytes())
        return
    base_path, new_path = map(Path, sys.argv[1:])
    if not base_path.is_file() or not new_path.is_file():
        raise SystemExit(125)
    base, current = base_path.read_bytes(), new_path.read_bytes()
    if b"\0" in base or b"\0" in current:
        raise SystemExit(125)
    try:
        base.decode("utf-8")
        current.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise SystemExit(125) from None

    with tempfile.TemporaryDirectory(prefix="pydifft-gd-moves-") as tmp:
        tmp = Path(tmp)
        (tmp / "new").mkdir()
        (tmp / "base").write_bytes(base)
        (tmp / "state.json").write_text(
            json.dumps({"new_path": str(new_path.resolve())})
        )
        render(tmp, current)
        script = tmp / "gd-moves.vim"
        script.write_text(
            "scriptencoding utf-8\n"
            "let s:dir = expand('<sfile>:p:h')\n"
            f"let s:python = {json.dumps(sys.executable)}\n"
            "call prop_type_add('PydifftMoveStart', {})\n"
            "call prop_type_add('PydifftMoveEnd', {})\n"
            "execute 'source ' . fnameescape(s:dir . '/move-props.vim')\n"
            "let s:tag = g:pydifft_move_tag\n"
            + r"""
function! s:TrackedClose(tag) abort
  if a:tag =~# '^\[→'
    return [line('.'), col('.') + len(a:tag), 1]
  endif
  if a:tag ==# '['
    let starts = prop_list(line('.'), {'types': ['PydifftMoveStart']})
    call filter(starts, {_, prop -> prop.col == col('.')})
    if empty(starts)
      return [0, 0, 0]
    endif
    let id = starts[0].id
  else
    let id = str2nr(matchstr(a:tag, '\x\+'), 16) * 2 + 1
  endif
  let closing = prop_find({'type': 'PydifftMoveEnd', 'id': id, 'both': 1,
        \ 'lnum': line('.'), 'col': col('.')}, 'f')
  if get(closing, 'length', 0) > 0
    return [closing.lnum, closing.col, closing.length]
  endif
  return [0, 0, 0]
endfunction

" Reload both panes once Python has rendered a newer generation of them.
" Unsaved edits in the right pane are never discarded: warn instead.
function! s:Sync(...) abort
  let generation = str2nr(get(readfile(s:dir . '/generation'), 0, '0'))
  if generation == s:generation || generation == 0
    return
  endif
  if getbufvar(winbufnr(2), '&modified') || mode() =~# '^[iR]'
    if s:warned < generation
      let s:warned = generation
      echohl WarningMsg
      echomsg 'gd: the file changed on disk. Undo or :e! to resync;'
            \ . ' writing now sends your edits to a recovery file.'
      echohl None
    endif
    return
  endif
  let s:generation = generation
  let here = winnr()
  for pane in [1, 2]
    execute pane . 'wincmd w'
    let view = winsaveview()
    silent edit!
    call winrestview(view)
  endfor
  execute 'source ' . fnameescape(s:dir . '/move-props.vim')
  let s:tag = g:pydifft_move_tag
  diffupdate
  windo call s:Mark()
  execute here . 'wincmd w'
endfunction

" Write the edits back to the real file, then reload both regenerated panes.
function! s:Refresh() abort
  let props = prop_list(1, {'end_lnum': -1, 'types': ['PydifftMoveEnd']})
  call writefile([json_encode(props)], s:dir . '/move-positions.json')
  let output = system(shellescape(s:python)
        \ . ' -m pydifftools.git_gd_moves --refresh ' . shellescape(s:dir)
        \ . ' ' . s:generation)
  if v:shell_error
    echohl ErrorMsg | echomsg trim(output) | echohl None
    " The edits went to a recovery file; show the restored pane.
    let s:generation = -1
  endif
  call s:Sync()
endfunction

autocmd BufWritePost <buffer> call s:Refresh()
let s:generation = str2nr(readfile(s:dir . '/generation')[0])
let s:warned = s:generation
call timer_start(500, function('s:Sync'), {'repeat': -1})

" Forward search from either pane. Diff mode binds the cursors, so the right
" pane's line matches the real file even from the left pane.
function! s:ForwardSearch() abort
  let right = win_getid(2)
  execute '!' . shellescape(s:python, 1)
        \ . ' -m pydifftools.command_line mfs --within-moves '
        \ . line('.', right) . ' '
        \ . shellescape(fnamemodify(bufname(winbufnr(right)), ':p'), 1)
endfunction
""" + MARKER_SCRIPT + "\n"
            "windo nnoremap <buffer> <silent> <C-f>s "
            ":call <SID>ForwardSearch()<CR>\n"
            "2wincmd w\n",
            encoding="utf-8",
        )
        new_name = new_path.name
        gvim = subprocess.Popen([
            "gvim", "-d", "-f", "-S", str(script), "--",
            str(tmp / ("old_" + new_name)), str(tmp / "new" / new_name),
        ])
        # {{{ Regenerate the panes whenever something else (an editor after
        # a forward-search jump, or cpb's linter) changes the new file.
        # GVim notices the new generation and reloads.
        signature = None
        while True:
            try:
                returncode = gvim.wait(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                pass
            try:
                stat = new_path.stat()
            except OSError:
                continue  # mid-replacement; check again shortly
            if (stat.st_ino, stat.st_size, stat.st_mtime_ns) == signature:
                continue
            signature = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
            with (tmp / "lock").open("w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                try:
                    changed = new_path.read_bytes()
                    if changed != (tmp / "current").read_bytes():
                        changed.decode("utf-8-sig")
                        render(tmp, changed)
                except (OSError, UnicodeDecodeError):
                    pass
        # }}}
        write_back(tmp)
        raise SystemExit(returncode)


if __name__ == "__main__":
    main()
