"""Filter declarations shared by preview and Word export."""

import os
from pathlib import Path


# also used by: word_export.py to apply shared filters to Word exports
def global_filters(metadata, source):
    if not isinstance(metadata, dict):
        return []
    key = "global-filters" if "global-filters" in metadata else (
        "filters-before-crossref"
    )
    values = metadata.get(key, [])
    if not isinstance(values, list) or not all(
        isinstance(value, str) and value for value in values
    ):
        raise ValueError(f"{key} must be a list of file paths in {source}")
    paths = {}
    for value in values:
        path = (Path(source).resolve().parent / value).resolve()
        if not path.is_file():
            raise FileNotFoundError(
                f"{key} file not found: {value!r} (resolved to {path})"
            )
        paths[str(path)] = None
    return list(paths)


# also used by: continuous.run_pandoc for multi-bibliography recovery
def trace_markdown_inputs(command, directory):
    """Record local Markdown opened by each Pandoc Lua filter."""
    log = directory / "includes"

    def lua_path(path):
        return '"' + "".join(
            f"\\{byte:03d}" for byte in os.fsencode(path)
        ) + '"'

    # {{{ Each command-line filter gets a fresh Lua state. Run it with its
    # original script path and log filenames with NUL separators so unusual
    # paths survive the round trip.
    for index, token in enumerate(command[:-1]):
        if token != "--lua-filter":
            continue
        wrapper = directory / f"filter-{index}.lua"
        wrapper.write_text(
            f"local log = {lua_path(log)}\n"
            f"PANDOC_SCRIPT_FILE = {lua_path(command[index + 1])}\n"
            r"""
local open = io.open
local function record(path)
    if type(path) ~= 'string' then return end
    if path:match('^%a[%w.+-]*://') then return end
    local extension = path:lower():match('%.(%a+)$')
    if extension ~= 'md' and extension ~= 'markdown' and extension ~= 'qmd'
    then return end
    if not pandoc.path.is_absolute(path) then
        path = pandoc.path.join{pandoc.system.get_working_directory(), path}
    end
    local file = open(log, 'ab')
    if file then
        file:write(path, '\0')
        file:close()
    end
end
io.open = function(path, mode)
    local file, message, code = open(path, mode)
    if file and (mode == nil or mode:sub(1, 1) == 'r') then record(path) end
    if file then return file end
    return file, message, code
end
local lines = io.lines
io.lines = function(path, ...)
    local result = table.pack(lines(path, ...))
    record(path)
    return table.unpack(result, 1, result.n)
end
local fetch = pandoc.mediabag.fetch
pandoc.mediabag.fetch = function(path)
    local mime, contents = fetch(path)
    record(path)
    return mime, contents
end
return dofile(PANDOC_SCRIPT_FILE)
""",
            encoding="utf-8",
        )
        command[index + 1] = str(wrapper)
    # }}}
    return log
