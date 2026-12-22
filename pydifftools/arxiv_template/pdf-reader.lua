-- Remove reviewer notes before Markdown assigns block structure to their contents.
local function strip_comments(markdown)
  local prose = {}
  local depth, start, search = 0, 1, 1
  local lower = markdown:lower()
  while true do
    local first, last, closing, author =
      lower:find('<(/?)(%a%a)com[%a%-]*>', search)
    if not first then break end
    if author == 'jf' or author == 'rs' then
      if depth == 0 then
        table.insert(prose, markdown:sub(start, first - 1))
      end
      if closing == '' then
        depth = depth + 1
      else
        depth = math.max(0, depth - 1)
      end
      if depth == 0 and closing == '/' then
        start = last + 1
      end
    end
    search = last + 1
  end
  assert(depth == 0, "Unclosed reviewer note in PDF input")
  table.insert(prose, markdown:sub(start))
  return table.concat(prose)
end

function Reader(sources, options)
  return pandoc.read(strip_comments(tostring(sources)), 'markdown-auto_identifiers', options)
end
