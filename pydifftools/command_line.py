# PYTHON_ARGCOMPLETE_OK

import argparse
import json
import sys
import os
import gzip
import time
from threading import Thread
import subprocess
import re
import nbformat
import difflib
import shutil
import importlib.util
import importlib.metadata
from pathlib import Path
from . import (
    match_spaces,
    split_conflict,
    outline,
    update_check,
)
from .continuous import cpb, FORWARD_SEARCH_HOST, FORWARD_SEARCH_PORT
from .forward_search import (
    ForwardSearchProtocolError,
    ForwardSearchUnavailable,
    send_forward_search,
    directory_port,
)
from .wrap_sentences import wr as wrap_sentences_wr  # registers wrap command
from .wrap_sentences import (  # registers wrchk command
    wrchk as wrap_sentences_wrchk,
)
from .separate_comments import tex_sepcomments
from .unseparate_comments import tex_unsepcomments
from .comment_functions import matchingbrackets
from .copy_files import copy_image_files
from .searchacro import replace_acros
from .rearrange_tex import run as rearrange_tex_run
from .git_reattach import reattach  # registers branch reattachment
from .git_gd import gd  # registers git difftool review command
from .word_merge import wmerge  # registers word-wise merge tool
from .pdf_diff import pd, git_pd  # registers PDF diff command
from .git_aliases import (
    GIT_ALIASES, install_git_alias, mergein_completer,
)
from .flowchart.watch_graph import wgrph
from .flowchart.graph import load_graph_yaml
from .notebook.tex_to_qmd import tex2qmd
from .notebook.fast_build import (
    qmdb,
    qmdinit,
    QMDB_FORWARD_SEARCH_HOST,
    QMDB_FORWARD_SEARCH_PORT,
    QMDB_PORT_ATTEMPTS,
)

from .command_registry import _COMMAND_SPECS, register_command
from .wrapping_options import (
    DEFAULT_WIDTH, DEFAULT_DESIRED_WIDTH,
    DEFAULT_TRAILING_DEPENDENT_PHRASE, WRAPPING_ARGUMENTS,
)

_ARGCOMPLETE_SPEC = importlib.util.find_spec("argcomplete")
if (
    _ARGCOMPLETE_SPEC is not None
    and _ARGCOMPLETE_SPEC.submodule_search_locations is not None
):
    _ARGCOMPLETE_COMPLETERS_SPEC = importlib.util.find_spec(
        "argcomplete.completers"
    )
else:
    _ARGCOMPLETE_COMPLETERS_SPEC = None
if _ARGCOMPLETE_SPEC is not None:
    import argcomplete
else:
    argcomplete = None
if _ARGCOMPLETE_COMPLETERS_SPEC is not None:
    from argcomplete.completers import FilesCompleter
else:
    FilesCompleter = None


def printed_exec(cmd):
    print("about to execute:\n", cmd)
    result = os.system(cmd)
    if result != 0:
        raise RuntimeError(
            "os.system failed for command:\n"
            + cmd
            + "\n\nTry running the command by itself"
        )


def errmsg():
    parser = build_parser()
    parser.print_help()
    sys.exit(1)


_ROOT = os.path.abspath(os.path.dirname(__file__))


def get_data(path):
    "return vbs and js scripts saved as package data"
    return os.path.join(_ROOT, path)


def wgrph_task_completer(prefix, parsed_args, **kwargs):
    # Provide case-insensitive task name completions for wgrph -t.
    if parsed_args is None or not hasattr(parsed_args, "yaml"):
        return []
    yaml_path = Path(parsed_args.yaml)
    if not yaml_path.exists():
        return []
    try:
        data = load_graph_yaml(str(yaml_path))
    except Exception:
        return []
    if "nodes" not in data:
        return []
    prefix_lower = prefix.lower()
    matches = []
    for name in data["nodes"]:
        if (
            "style" in data["nodes"][name]
            and data["nodes"][name]["style"] == "completed"
        ):
            continue
        if name.lower().startswith(prefix_lower):
            # Preserve case-insensitive matches even when the typed prefix
            # doesn't match case so argcomplete still accepts the suggestion.
            if name.startswith(prefix):
                matches.append(name)
            else:
                matches.append(prefix + name[len(prefix) :])
    return matches


def recursive_include_search(directory, basename, does_it_input):
    with open(
        os.path.join(directory, basename + ".tex"), "r", encoding="utf-8"
    ) as fp:
        alltxt = fp.read()
    # we're only sensitive to the name of the file, not the directory that it's
    # in
    pattern = re.compile(
        r"\n[^%]*\\(?:input|include)[{]((?:[^}]*/)?" + does_it_input + ")[}]"
    )
    for actual_name in pattern.findall(alltxt):
        print(basename + " directly includes " + does_it_input)
        return True, actual_name
    print(
        "file %s didn't directly include '%s' -- I'm going to look for the"
        " files that it includes" % (basename, does_it_input)
    )
    pattern = re.compile(r"\n[^%]*\\(?:input|include)[{]([^}]+)[}](.*)")
    for inputname, extra in pattern.findall(alltxt):
        if "\\input" in extra or "\\include" in extra:
            raise IOError(
                "Don't put multiple include or input statements on one lien"
                " --> are you trying to make my life difficult!!!??? "
            )
        print("%s includes input file:" % basename, inputname)
        retval, actual_name = recursive_include_search(
            directory, os.path.normpath(inputname), does_it_input
        )
        if retval:
            return True, actual_name
    return False, ""


def look_for_pdf(directory, origbasename):
    """look for pdf -- if found return tuple(True, the basename of the pdf, the
    basename of the tex) else return tuple(False, "", "")"""
    found = False
    basename = ""
    actual_name = ""
    for fname in os.listdir(directory):
        if fname[-4:] == ".tex":
            basename = fname[:-4]
            print("found tex file", basename)
            if os.path.exists(os.path.join(directory, basename + ".pdf")):
                print("found matching tex/pdf pair", basename)
                retval, actual_name = recursive_include_search(
                    directory, basename, origbasename
                )
                if retval:
                    return True, basename, actual_name
                if not found:
                    print("but it doesn't seem to include", origbasename)
                    print("about to check for other inputs")
    return found, basename, actual_name


@register_command(
    "Make a python script from a notebook file, following certain rules."
)
def nb2py(arguments):
    assert arguments[0].endswith(".ipynb"), (
        "this is supposed to be called with a .ipynb file argument! (arguments"
        " are %s)" % repr(arguments)
    )
    nb = nbformat.read(arguments[0], nbformat.NO_CONVERT)
    last_was_markdown = False
    jupyter_magic_re = re.compile(r"%(.*)")
    code_counter = 1
    with open(
        arguments[0].replace(".ipynb", ".py"), "w", encoding="utf-8"
    ) as fpout:
        for j in nb.cells:
            lines = j["source"].split("\n")
            if j["cell_type"] == "markdown":
                for line in lines:
                    fpout.write("# " + line + "\n")
                if len(lines[-1]) > 0:
                    # print "markdown, last is",repr(j['source'][-1])
                    fpout.write("\n")
                last_was_markdown = True
            elif j["cell_type"] == "code":
                # fpout.write("start code\n")
                if not last_was_markdown:
                    fpout.write("# In[%d]:\n\n" % code_counter)
                    code_counter += 1
                for line in lines:
                    m = jupyter_magic_re.match(line)
                    if m:
                        fpout.write(
                            "get_ipython().magic(u'%s')\n" % m.groups()[0]
                        )
                    else:
                        fpout.write(line + "\n")
                if len(lines[-1]) > 0:
                    # print "code, last is",repr(j['source'][-1])
                    fpout.write("\n")
                last_was_markdown = False
                # fpout.write("end code\n")
            else:
                raise ValueError("Unknown cell type")


@register_command(
    "Make a notebook file from a python script, following certain rules."
)
def py2nb(arguments):
    jupyter_magic_re = re.compile(
        r"^get_ipython\(\).(?:run_line_)?magic\((?:u?['\"]([^'\"]*)['\"])?"
        + 6 * r"(?:u?, *['\"]([^'\"]*)['\"])?"
        + r"\)"
    )
    jupyter_cellmagic_re = re.compile(
        r"^get_ipython\(\).run_cell_magic\((?:u?['\"]([^'\"]*)['\"])?"
        + 6 * r"(?:u?, *['\"]([^'\"]*)['\"])?"
        + r"\)\)"
    )
    assert len(arguments) == 1, "py2nb should only be called with one argument"
    assert arguments[0].endswith(".py"), (
        "this is supposed to be called with a .py file argument! (arguments"
        " are %s)" % repr(arguments)
    )
    with open(arguments[0], encoding="utf-8") as fpin:
        text = fpin.read()
    text = text.split("\n")
    newtext = []
    in_code_cell = False
    last_line_empty = True
    for thisline in text:
        if thisline.startswith("#"):
            if thisline.startswith("#!") and "python" in thisline:
                pass
            elif thisline.startswith("# coding: utf-8"):
                pass
            elif thisline.startswith("# In["):
                in_code_cell = False
            elif thisline.startswith("# Out["):
                pass
            elif thisline.startswith("# "):
                # this is markdown only if the previous line was empty
                if last_line_empty:
                    newtext.append("# <markdowncell>")
                    in_code_cell = False
                newtext.append(thisline)
            last_line_empty = False
        elif len(thisline) == 0:
            last_line_empty = True
            newtext.append(thisline)
        else:
            if not in_code_cell:
                newtext.append("# <codecell>")
                in_code_cell = True
            m = jupyter_magic_re.match(thisline)
            if m:
                thisline = "%" + " ".join(
                    (j for j in m.groups() if j is not None)
                )
            else:
                m = jupyter_cellmagic_re.match(thisline)
                if m:
                    thisline = "%%" + " ".join(
                        (j for j in m.groups() if j is not None)
                    )
            newtext.append(thisline)
            last_line_empty = False
    text = "\n".join(newtext)

    text += """
# <markdowncell>
# If you can read this, reads_py() is no longer broken! 

    """

    nbook = nbformat.v3.reads_py(text)

    nbook = nbformat.v4.upgrade(nbook)  # Upgrade nbformat.v3 to nbformat.v4
    nbook.metadata.update(
        {
            "kernelspec": {
                "name": "Python [Anaconda2]",
                "display_name": "Python [Anaconda2]",
                "language": "python",
            }
        }
    )

    jsonform = nbformat.v4.writes(nbook) + "\n"
    with open(
        arguments[0].replace(".py", ".ipynb"), "w", encoding="utf-8"
    ) as fpout:
        fpout.write(jsonform)


@register_command(
    "use a compiled latex original (first arg) to generate a synctex file for"
    " a scanned document (second arg), e.g.  with handwritten markup"
)
def gensync(arguments):
    with gzip.open(arguments[0].replace(".pdf", ".synctek.gz")) as fp:
        orig_synctex = fp.read()
        fp.close()
    # since the new synctex is in a new place, I need to tell it
    # how to get back to the original place
    relative_path = os.path.relpath(
        os.path.dir(arguments[0]), os.path.dir(arguments[1])
    )
    base_fname = arguments[0].replace(".pdf", "")
    new_synctex = orig_synctex.replace(base_fname, relative_path + base_fname)
    new_synctex = orig_synctex
    with gzip.open(arguments[1].replace(".pdf", ".synctek.gz")) as fp:
        fp.write(new_synctex)
        fp.write(arguments[1].replace())
        fp.close()


@register_command("rearrange TeX file based on a .rrng plan")
def rrng(arguments):
    rearrange_tex_run(arguments)


@register_command(
    "git forward search, with arguments",
    "git forward search, with arguments\n\n- file\n- line",
)
def gvr(arguments):
    cmd = ["gvim"]
    cmd.append("--remote-wait-silent")
    cmd.append("+" + arguments[1])
    cmd.append(arguments[0])
    subprocess.Popen(" ".join(cmd))  # this is forked
    time.sleep(0.3)
    cmd = ["gvim"]
    cmd.append("--remote-send")
    cmd.append('"zO"')
    time.sleep(0.3)
    cmd = ["gvim"]
    cmd.append("--remote-send")
    cmd.append('":cd %:h\n"')
    subprocess.Popen(" ".join(cmd))


@register_command(
    "match whitespace",
    description=(
        "Match source whitespace to a reference. Markdown alignment preserves "
        "the working copy's HTML comment placement. The wrapping options "
        "apply to LaTeX files."
    ),
    filename_extensions={"arguments": [".md", ".tex"]},
    argument_options={
        **WRAPPING_ARGUMENTS,
        "arguments": {
            "nargs": 2, "metavar": ("REFERENCE", "FILE"),
            "help": "Reference file and current file to reflow.",
        },
    },
)
def wmatch(
    arguments, wrapnumber=DEFAULT_WIDTH,
    trailing_dependent_phrase=DEFAULT_TRAILING_DEPENDENT_PHRASE,
    desired_width=DEFAULT_DESIRED_WIDTH,
):
    match_spaces.run(
        arguments, wrapnumber, trailing_dependent_phrase, desired_width,
    )


@register_command("split conflict")
def sc(arguments):
    split_conflict.run(arguments)


@register_command("export a clean Word document")
def docx(filename):
    from .word_export import word_export

    word_export(filename)


@register_command("word diff")
def wd(arguments):
    from pathlib import Path
    from .word_export import word_export

    if len(arguments) >= 2 and Path(arguments[1]).suffix.lower() == ".md":
        target = Path(arguments[1])
        source = target
        if os.environ.get("GIT_DIFF_TOOL") == "docx" and target.is_absolute():
            prefix = Path(os.environ.get("GIT_PREFIX", ""))
            possible = list(prefix.rglob(target.name))
            if len(possible) == 1:
                source = possible[0]
        if word_export(
            source, baseline=arguments[0], target=target,
            legacy=len(arguments) != 2,
        ):
            return
    if arguments[0].find("Temp") > 0:
        # {{{ if it's a temporary file, I need to make a real copy to run
        #     pandoc on
        fp = open(arguments[0], encoding="utf-8")
        contents = fp.read()
        fp.close()
        target = Path(arguments[1])
        old_source = target.with_stem(target.stem + "_old")
        fp = open(old_source, "w", encoding="utf-8")
        fp.write(contents)
        fp.close()
        arguments[0] = str(old_source)
        # }}}
    word_files = [str(Path(x).with_suffix(".docx")) for x in arguments[:2]]
    local_dir = os.path.dirname(arguments[1])
    print("local directory:", local_dir)
    for j in range(2):
        if arguments[0][-5:] == ".docx":
            print(
                "the first argument has a docx extension, so I'm bypassing the"
                " pandoc step"
            )
        else:
            cmd = ["pandoc"]
            cmd += [arguments[j]]
            cmd += ["--csl=edited-pmid-format.csl"]
            cmd += ["--bibliography library_abbrev_utf8.bib"]
            cmd += ["-s --smart"]
            if len(arguments) > 2:
                if arguments[2][-5:] == ".docx":
                    cmd += ["--reference-docx=" + arguments[2]]
                else:
                    raise RuntimeError(
                        "if you pass three arguments to wd, then the third"
                        " must be a template for the word document"
                    )
            elif os.path.isfile(local_dir + os.path.sep + "template.docx"):
                # by default, use template.docx in the current directory
                cmd += [
                    "--reference-docx="
                    + local_dir
                    + os.path.sep
                    + "template.docx"
                ]
            cmd += ["-o"]
            cmd += [word_files[j]]
            print("about to run", " ".join(cmd))
            os.system(" ".join(cmd))
    cmd = ["start"]
    cmd += [get_data("diff-doc.js")]
    print("word files are", word_files)
    if word_files[0].find("C:") > -1:
        cmd += [word_files[0]]
    else:
        cmd += [os.getcwd() + os.path.sep + word_files[0]]
    cmd += [os.getcwd() + os.path.sep + word_files[1]]
    print("about to run", " ".join(cmd))
    os.system(" ".join(cmd))


@register_command("Reverse search")
def rs(arguments):
    cmd = [
        "gvim",
        "--servername",
        "GVIM",
        "--remote",
        f"+{arguments[0]} {arguments[1]}",
    ]
    os.system(" ".join(cmd))
    cmd = ["wmctrl", "-a", "GVIM"]
    os.system(" ".join(cmd))
    time.sleep(0.5)
    cmd = ["gvim", "--remote-send", "'<esc>zO:cd %:h'<enter>"]
    os.system(" ".join(cmd))


@register_command(
    "smart latex forward-search",
    "smart latex forward-search\n"
    "currently this works specifically for sumatra pdf located\n"
    'at "C:\\Program Files\\SumatraPDF\\SumatraPDF.exe",\n'
    "but can easily be adapted based on os, etc.\n"
    "Add the following line (or something like it) to your vimrc:\n"
    'map <c-F>s :cd %:h\\|sil !pydifft fs %:p <c-r>=line(".")<cr><cr>\n'
    "it will map Cntrl-F s to a forward search.",
)
def fs(arguments):
    texfile, lineno = arguments
    texfile = os.path.normpath(os.path.abspath(texfile))
    directory, texfile = texfile.rsplit(os.path.sep, 1)
    assert texfile[-4:] == ".tex", "needs to be called .tex"
    origbasename = texfile[:-4]
    if os.name == "posix":
        # linux
        cmd = ["zathura --synctex-forward"]
        assert shutil.which("zathura"), (
            "first, install zathura, then set ~/.config/zathura/zathurarc"
            "to include"
            'set synctex-editor-command "pydifft rs %{line} %{input}"'
        )
    else:
        # windows
        cmd = ["start sumatrapdf -reuse-instance"]
    if os.path.exists(os.path.join(directory, origbasename + ".pdf")):
        temp = os.path.join(directory, origbasename + ".pdf")
        cmd.append(f"{lineno}:0:{texfile} {temp}")
        tex_name = origbasename
    else:
        print("no pdf file for this guy, looking for one that has one")
        found, basename, tex_name = look_for_pdf(directory, origbasename)
        if not found:
            while os.path.sep in directory and directory.lower()[-1] != ":":
                build_nb = os.path.join(directory, "build_nb")
                directory, _ = directory.rsplit(os.path.sep, 1)
                if os.path.exists(build_nb):
                    print("looking for a build_nb subdirectory")
                    found, basename, tex_name = look_for_pdf(
                        build_nb, origbasename
                    )
                    if found:
                        directory = build_nb
                        break
                print("looking one directory up, in ", directory)
                found, basename, tex_name = look_for_pdf(
                    directory, origbasename
                )
                if found:
                    break
        if not found:
            raise IOError("This is not the PDF you are looking for!!!")
        print("result:", directory, origbasename, found, basename, tex_name)
        # file has been found, so add to the command
        cmd.append(
            f"{lineno}:0:{tex_name}.tex"
            f" {os.path.join(directory, basename + '.pdf')}"
        )
    if os.name == "posix":
        cmd.append("&")
    else:
        cmd.append("-forward-search")
        cmd.append(tex_name + ".tex")
        cmd.append("%s -fwdsearch-color ff0000" % lineno)
    print("changing to directory", directory)
    os.chdir(directory)
    print("about to execute:\n\t", " ".join(cmd))
    os.system(" ".join(cmd))
    if os.name == "posix":
        cmd = ["wmctrl", "-a", basename + ".pdf"]
        os.system(" ".join(cmd))


MFS_VIMRC = (
    "nnoremap <silent> <C-f>s :execute '!pydifft mfs ' . line('.')"
    " . ' ' . shellescape(expand('%:p'), 1)<CR>"
)


@register_command(
    "jump to a Markdown preview by source line and file",
    help={
        "within_moves": (
            "FILE is the right pane of a gd --show-moves comparison; jump "
            "to the same line of the file it was generated from."
        ),
    },
)
def mfs(line, file, within_moves=False):
    if not re.fullmatch(r"[0-9]+", str(line)) or int(line) < 1:
        raise ValueError("Expected a positive line number. Vimrc: " + MFS_VIMRC)
    if within_moves:
        # {{{ swap the move-annotated temp pane for the file it came from
        # The pane lives at TMP/new/NAME beside TMP/state.json, which records
        # the real path. Move markers never insert line breaks, so line
        # numbers already agree with the saved real file.
        state = Path(file).resolve().parent.parent / "state.json"
        try:
            file = json.loads(state.read_text())["new_path"]
        except (OSError, ValueError, KeyError) as exc:
            raise RuntimeError(
                f"{file} is not the right pane of a gd --show-moves "
                "comparison."
            ) from exc
        # }}}
    source = os.path.realpath(file)
    search_text = json.dumps({"source": source, "line": int(line)})
    socket_addresses = [(FORWARD_SEARCH_HOST, FORWARD_SEARCH_PORT)] + [
        (QMDB_FORWARD_SEARCH_HOST, QMDB_FORWARD_SEARCH_PORT + offset)
        for offset in range(QMDB_PORT_ATTEMPTS)
    ]

    def try_existing_listener():
        protocol_errors = []
        delivered = False
        addresses = socket_addresses
        try:
            route = directory_port(socket_addresses[0], source)
        except ForwardSearchUnavailable:
            route = None
        except ForwardSearchProtocolError as exc:
            raise RuntimeError(
                "Refusing to open another browser window: " + str(exc)
            ) from exc
        if route and route["registry"]:
            if route["port"] is not None:
                try:
                    send_forward_search(
                        (FORWARD_SEARCH_HOST, route["port"]), search_text
                    )
                    return True
                except ForwardSearchUnavailable:
                    directory_port(socket_addresses[0], source, port=None)
            addresses = socket_addresses[1:]
        for address in addresses:
            if route and route["registry"] and address != socket_addresses[0]:
                try:
                    candidate = directory_port(address, source)
                except ForwardSearchUnavailable:
                    continue
                except ForwardSearchProtocolError as exc:
                    protocol_errors.append(str(exc))
                    continue
                if candidate["registry"]:
                    if candidate["port"] is None:
                        continue
                    address = (FORWARD_SEARCH_HOST, candidate["port"])
            try:
                send_forward_search(address, search_text)
            except ForwardSearchUnavailable:
                continue
            except ForwardSearchProtocolError as exc:
                protocol_errors.append(str(exc))
                continue
            if address == socket_addresses[0]:
                return True
            delivered = True
        if delivered:
            return True
        if protocol_errors:
            raise RuntimeError(
                "A forward-search port accepted the connection but did not "
                "acknowledge the pydifft protocol. Refusing to open another "
                "browser window.\n" + "\n".join(protocol_errors)
            )
        return False

    if not try_existing_listener():
        if not source.endswith(".md") or not os.path.isfile(source):
            raise RuntimeError(f"No preview is listening for {source}.")
        pid = os.fork()
        if pid == 0:
            try:
                cpb(source)
            finally:
                os._exit(0)
        # Wait up to 20 seconds so the child can bring up the listener,
        # then resend the forward-search text.
        for _ in range(80):
            if try_existing_listener():
                return
            time.sleep(0.25)
        else:
            raise RuntimeError(
                "Started cpb automatically, but no acknowledged forward "
                "search endpoint came up within 20 seconds."
            )


@register_command("Convert xml to xlsx")
def xx(arguments):
    format_codes = {
        "csv": 6,
        "xlsx": 51,
        "xml": 46,
    }  # determined by microsoft vbs
    cmd = ["start"]
    cmd += [get_data("xml2xlsx.vbs")]
    first_ext = arguments[0].split(".")[-1]
    second_ext = arguments[1].split(".")[-1]
    for j in arguments[0:2]:
        if j.find("C:") > -1:
            cmd += [j]
        else:
            cmd += [os.getcwd() + os.path.sep + j]
    cmd += [str(format_codes[j]) for j in [first_ext, second_ext]]
    print("about to run", " ".join(cmd))
    os.system(" ".join(cmd))


@register_command("compare files, and rank by how well they compare")
def cmp(arguments):
    target = arguments[0]
    arguments = arguments[1:]
    with open(target, encoding="utf-8") as fp:
        base_txt = fp.read()
    retval = {}
    for j in arguments:
        with open(j, encoding="utf-8") as fp:
            retval[j] = difflib.SequenceMatcher(
                None, base_txt, fp.read()
            ).ratio()
    print(
        "\n".join(
            str(v) + "-->" + str(k)
            for k, v in sorted(
                retval.items(), key=lambda item: item[1], reverse=True
            )
        )
    )


@register_command("tex separate comments")
def sepc(arguments):
    tex_sepcomments(arguments[0])


@register_command("tex unseparate comments")
def unsepc(arguments):
    tex_unsepcomments(arguments[0])


@register_command("convert annotated TeX sources to DOCX via pandoc")
def tex2docx(arguments):
    filename = arguments[0]
    assert filename[-4:] == ".tex"
    basename = filename[:-4]
    with open("%s.tex" % basename, "r", encoding="utf-8") as fp:
        content = fp.read()
    comment_re = re.compile(r"\\pdfcomment([A-Z]+)\b")
    thismatch = comment_re.search(
        content
    )  # match doesn't work with newlines, apparently
    while thismatch:
        a = thismatch.start()
        b, c = matchingbrackets(content, a, "{")
        content = (
            content[:a]
            + content[a + 1 : b]
            + "("
            + content[b + 1 : c]
            + ")"
            + content[c + 1 :]
        )
        thismatch = comment_re.search(content)
    with open("%s_parencomments.tex" % basename, "w", encoding="utf-8") as fp:
        fp.write(r"\renewcommand{\nts}[1]{\textbf{\textit{#1}}}" + "\n")
        fp.write(content)
    printed_exec(
        "pandoc %s_parencomments.tex -f latex+latex_macros -o %s.md"
        % ((basename,) * 2)
    )
    with open("%s.md" % basename, "r", encoding="utf-8") as fp:
        content = fp.read()
    thisid = 2
    comment_re = re.compile(r"pdfcomment([A-Z]+)\(")
    thismatch = comment_re.search(
        content
    )  # match doesn't work with newlines, apparently
    while thismatch:
        a = thismatch.start()
        b, c = matchingbrackets(content, a, "(")
        author = thismatch.groups()[0]
        content = (
            content[:a]
            + '[%s]{.comment-start id="%d" author="%s"}'
            % (content[b + 1 : c], thisid, author)
            + '[]{.comment-end id="%d"}' % thisid
            + content[c + 1 :]
        )
        thisid += 1
        thismatch = comment_re.search(content)
    with open("%s.md" % basename, "w", encoding="utf-8") as fp:
        fp.write(content)
    printed_exec("pandoc %s.md -o %s.docx" % ((basename,) * 2))
    printed_exec("start %s.docx" % (basename))


@register_command("convert DOCX documents back to TeX while cleaning markup")
def docx2tex(arguments):
    filename = arguments[0]
    assert filename[-5:] == ".docx"
    basename = filename[:-5]
    printed_exec(
        "pandoc %s.docx --track-changes=all -o %s.md" % ((basename,) * 2)
    )
    with open("%s.md" % basename, "r", encoding="utf-8") as fp:
        content = fp.read()
    citation_re = re.compile(r"\\\[\\@")
    thismatch = citation_re.search(
        content
    )  # match doesn't work with newlines, apparently
    while thismatch:
        a, b = matchingbrackets(content, thismatch.start(), "[")
        content = (
            content[: a - 1] + content[a:b].replace("\\", "") + content[b:]
        )
        thismatch = citation_re.search(content)
    with open("%s.md" % basename, "w", encoding="utf-8") as fp:
        fp.write(content)
    printed_exec(
        "pandoc %s.md --biblatex -r markdown-auto_identifiers -o %s_reconv.tex"
        % ((basename,) * 2)
    )
    print("about to match spaces:")
    match_spaces.run((basename + ".tex", basename + "_reconv.tex"))
    with open("%s_reconv.tex" % basename, "r", encoding="utf-8") as fp:
        content = fp.read()
    citation_re = re.compile(r"\\autocite\b")
    content = citation_re.sub(r"\\cite", content)
    paragraph_re = re.compile(r"\n\n(\\paragraph{.*)\n\n")
    content = paragraph_re.sub(r"\1", content)
    # {{{ convert \( to dollars
    math_re = re.compile(r"\\\(")
    thismatch = math_re.search(
        content
    )  # match doesn't work with newlines, apparently
    while thismatch:
        a = thismatch.start()
        b, c = matchingbrackets(content, a, "(")
        content = (
            content[:a] + "$" + content[a + 1 : b] + "$" + content[c + 1 :]
        )
        thismatch = math_re.search(content)
    # }}}
    with open("%s_reconv.tex" % basename, "w", encoding="utf-8") as fp:
        fp.write(content)


@register_command(
    "make a gzip file suitable for arxiv (currently only test on linux)"
)
def arxiv(arguments):
    ROOT_TEX = arguments[0].strip(".tex")
    project_name = Path.cwd().name
    TARGET_DIR = Path(f"../{project_name}_forarxiv/")
    include_suppinfo = False
    copy_image_files(ROOT_TEX, project_name, TARGET_DIR, include_suppinfo)
    os.chdir(Path.cwd().parent)
    output_filename = f"{project_name}_forarxiv.tgz"
    # create tar process
    tar = subprocess.Popen(
        ["tar", "cf", "-", TARGET_DIR.name], stdout=subprocess.PIPE
    )
    # create gzip process, using tar's stdout as its stdin
    gzip = subprocess.Popen(
        ["gzip", "-9"], stdin=tar.stdout, stdout=subprocess.PIPE
    )
    # close tar's stdout so it doesn't hang around waiting for input
    tar.stdout.close()
    # write gzip's stdout to a file
    with open(output_filename, "wb") as fp:
        shutil.copyfileobj(gzip.stdout, fp)
    gzip.stdout.close()


@register_command(
    "look for the file myacronyms.sty (locally or in texmf) and use it"
    " substitute your acronyms"
)
def ac(arguments):
    # Run kpsewhich and capture the output
    kpsewhich_output = subprocess.run(
        ["kpsewhich", "myacronyms.sty"], capture_output=True, text=True
    )

    # Convert the string to a pathlib Path object if the file was found, else
    # assign None
    path = (
        Path(kpsewhich_output.stdout.strip())
        if kpsewhich_output.returncode == 0
        else None
    )
    print("I'm using the acronyms in", path)
    replace_acros(path)


@register_command(
    "Paste mark down as formatted text into email, etc. (Tested on linux)"
)
def pmd(arguments):
    # pandoc input.md -t html -o - | xclip -selection clipboard -t text/html
    p1 = subprocess.Popen(
        ["pandoc", arguments[0], "-t", "html", "-o", "-"],
        stdout=subprocess.PIPE,
    )
    subprocess.run(
        ["xclip", "-selection", "clipboard", "-t", "text/html"],
        stdin=p1.stdout,
        check=True,
    )
    p1.stdout.close()
    p1.wait()


def _subcommand_help_hint(prog):
    return (
        f"*** Run '{prog} --help <subcommand>' to learn about "
        "subcommand options. ***"
    )


class PyDiffArgumentParser(argparse.ArgumentParser):
    """ArgumentParser with a clearer root-level missing-subcommand hint."""

    def __init__(self, *args, is_root_parser=False, **kwargs):
        super().__init__(*args, **kwargs)
        self._pydifft_is_root_parser = is_root_parser

    def error(self, message):
        if self._pydifft_is_root_parser:
            self.print_usage(sys.stderr)
            hint = _subcommand_help_hint(self.prog)
            self.exit(2, f"{self.prog}: error: {message}\n{hint}\n")
        super().error(message)


def build_parser():
    parser = PyDiffArgumentParser(
        formatter_class=argparse.RawDescriptionHelpFormatter,
        is_root_parser=True,
    )
    parser.add_argument(
        "--ver",
        "--version",
        action="version",
        version=importlib.metadata.version("pyDiffTools"),
    )
    parser.epilog = _subcommand_help_hint(parser.prog)
    parser._pydifft_subparsers = {}
    subparsers = parser.add_subparsers(dest="command", title="commands")
    # Consume installer names exclusively, including during completion.
    # argparse does not validate REMAINDER choices; main checks them first.
    subparsers.container.add_argument(
        "--add_to_git", nargs=argparse.REMAINDER, choices=list(GIT_ALIASES),
        help=("Install one or more global Git aliases: gd, pd, tree, mergein, reattach "
              "(without a subcommand)."),
    )
    for name, spec in _COMMAND_SPECS.items():
        subparser = subparsers.add_parser(
            name,
            help=spec["help"],
            description=spec["description"],
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        arguments = []
        if "arguments" in spec:
            arguments = spec["arguments"]
        for argument in arguments:
            flags = argument["flags"]
            kwargs = dict(argument["kwargs"])
            action = subparser.add_argument(*flags, **kwargs)
            # {{{ attach filename completer
            allowednames = argument.get("completion_allowednames")
            if FilesCompleter is not None and allowednames is not None:
                action.completer = FilesCompleter(allowednames=allowednames)
            # }}}
            if name == "wgrph" and action.dest == "t":
                # Offer case-insensitive completions for incomplete task names.
                action.completer = wgrph_task_completer
            if name == "mergein" and action.dest in ("branch", "remote"):
                action.completer = mergein_completer
        subparser.set_defaults(_handler=spec["handler"])
        parser._pydifft_subparsers[name] = subparser
    return parser


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    if argv[:2] == ["pd", "--git"]:
        return git_pd(argv[2:])
    if argv and argv[0] in ("--ver", "--version"):
        build_parser().parse_args(argv)
        return
    # Run the PyPI update check once per UTC day per inherited environment.
    today = time.strftime("%Y-%m-%d", time.gmtime())
    already_checked_today = (
        "PYDIFFTOOLS_UPDATE_CHECK_LAST_RAN_UTC_DATE" in os.environ
        and os.environ["PYDIFFTOOLS_UPDATE_CHECK_LAST_RAN_UTC_DATE"] == today
    )
    if not already_checked_today:
        os.environ["PYDIFFTOOLS_UPDATE_CHECK_LAST_RAN_UTC_DATE"] = today
        def report_update():
            current_version, latest_version, is_outdated = (
                update_check.check_update("pyDiffTools")
            )
            if is_outdated and latest_version is not None:
                print(
                    "A new pyDiffTools version is available "
                    f"(installed {current_version}, latest {latest_version}).",
                    file=sys.stderr,
                )

        # DNS resolution can exceed urlopen's socket timeout.
        if argv and argv[0] in {"cpb", "gd"}:
            Thread(target=report_update, daemon=True).start()
        else:
            report_update()
    parser = build_parser()
    # {{{ run argcomplete
    if argcomplete is not None:
        # Only suggest options after the user types '-' so bare
        # `pydifft <tab>` offers subcommands only.
        try:
            argcomplete.autocomplete(
                parser,
                always_complete_options=False,
                exit_method=os._exit,
                output_stream=None,
            )
        except TypeError as exc:
            if "unexpected keyword argument" not in str(exc):
                raise
            # Test stubs may provide a minimal autocomplete(parser) shim only.
            argcomplete.autocomplete(parser)
    # }}}
    if not argv:
        parser.print_help()
        return
    if argv[0] in ("-h", "--help") and len(argv) > 1:
        subcommand = argv[1]
        if subcommand in parser._pydifft_subparsers:
            parser._pydifft_subparsers[subcommand].print_help()
            return
    # gd forwards Git's options verbatim, including leading --cached/-M.
    # argparse's REMAINDER only accepts those after a positional argument.
    if argv[0] == "gd":
        option_end = argv.index("--") if "--" in argv else len(argv)
        if any(arg in ("-h", "--help") for arg in argv[1:option_end]):
            parser._pydifft_subparsers["gd"].print_help()
            return
        return gd(argv[1:])
    if argv[:1] == ["mfs"] and not any(
        flag in argv[1:] for flag in ("-h", "--help")
    ):
        args = argv[1:]
        option_end = args.index("--") if "--" in args else len(args)
        if "--within-moves" in args[:option_end]:
            args.remove("--within-moves")
        after_dashes = args[:1] == ["--"]
        if after_dashes:
            args = args[1:]
        if (
            len(args) != 2
            or not re.fullmatch(r"[0-9]+", args[0])
            or not args[0].strip("0")
            or not args[1]
            or (not after_dashes and args[1].startswith("-"))
        ):
            parser._pydifft_subparsers["mfs"].error(
                "expected a positive decimal LINE and a FILE\n"
                "Suggested vimrc mapping:\n" + MFS_VIMRC
            )
    namespace = parser.parse_args(argv)
    if namespace.add_to_git is not None:
        if not namespace.add_to_git:
            parser.error("--add_to_git requires at least one command name")
        unknown_names = [
            name for name in namespace.add_to_git if name not in GIT_ALIASES
        ]
        if unknown_names:
            parser.error(
                "unknown Git alias name(s): " + ", ".join(unknown_names)
            )
        if namespace.command is not None:
            parser.error("--add_to_git cannot be combined with a subcommand")
        for name in dict.fromkeys(namespace.add_to_git):
            install_git_alias(
                name, GIT_ALIASES[name], preserve_existing=(name == "gd"),
            )
        return
    if namespace.command is None:
        parser.error("a subcommand or --add_to_git is required")
    # Shared wrapping arguments are validated identically for each command.
    if hasattr(namespace, "wrapnumber") and namespace.wrapnumber < 1:
        parser._pydifft_subparsers[namespace.command].error(
            "--wrapnumber must be at least 1"
        )
    if getattr(namespace, "desired_width", 45) < 1:
        parser.error("--desired-width must be at least 1")
    if getattr(namespace, "trailing_dependent_phrase",
               getattr(namespace, "punctuation_slop", 0)) < 0:
        parser._pydifft_subparsers[namespace.command].error(
            "--trailing-dependent-phrase must be nonnegative"
        )
    if (
        namespace.command == "cpb"
        and namespace.comments_to_margin
        and namespace.no_comments
    ):
        parser._pydifft_subparsers["cpb"].error(
            "argument --no-comments: not allowed with argument "
            "--comments-to-margin"
        )
    if (
        namespace.command == "qmdb"
        and namespace.always_code
        and namespace.no_code
    ):
        parser._pydifft_subparsers["qmdb"].error(
            "argument --no-code: not allowed with argument --always-code"
        )
    handler = namespace._handler
    handler_kwargs = dict(vars(namespace))
    handler_kwargs.pop("_handler", None)
    handler_kwargs.pop("command", None)
    handler_kwargs.pop("add_to_git", None)
    # {{{ explain Chrome and ChromeDriver version mismatches
    from selenium.common.exceptions import SessionNotCreatedException

    try:
        handler(**handler_kwargs)
    except SessionNotCreatedException as exc:
        details = str(exc)
        driver_match = re.search(
            r"ChromeDriver only supports Chrome version (\d+)",
            details,
        )
        browser_match = re.search(
            r"Current browser version is (\d+)",
            details,
        )
        if driver_match is None or browser_match is None:
            raise

        driver_major = int(driver_match.group(1))
        browser_major = int(browser_match.group(1))
        print(
            "pydifft: Chrome could not start because ChromeDriver "
            f"{driver_major} and Chrome {browser_major} do not match.",
            file=sys.stderr,
        )
        if shutil.which("apt-get") is not None:
            if browser_major < driver_major:
                binary_match = re.search(
                    r"binary path ([^;\n]+)",
                    details,
                )
                browser_binary = (
                    binary_match.group(1) if binary_match is not None else ""
                )
                browser_package = (
                    "chromium"
                    if "chromium" in browser_binary
                    else "google-chrome-stable"
                )
                packages = browser_package
            elif driver_major < browser_major:
                packages = "chromium-driver"
            else:
                packages = "google-chrome-stable chromium-driver"
            print(
                "Update the older system package:\n"
                "  sudo apt update\n"
                f"  sudo apt install --only-upgrade {packages}",
                file=sys.stderr,
            )
        else:
            print(
                "Update the older Chrome or ChromeDriver installation so "
                "their major versions match.",
                file=sys.stderr,
            )
        print(
            "Then retry. You can verify the versions with:\n"
            "  google-chrome --version\n"
            "  chromedriver --version",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
    # }}}


if __name__ == "__main__":
    main()
