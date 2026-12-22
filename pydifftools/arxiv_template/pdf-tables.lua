local alignments = {AlignDefault = 'l', AlignLeft = 'l', AlignCenter = 'c', AlignRight = 'r'}

local function latex(blocks)
  return pandoc.write(pandoc.Pandoc(blocks), 'latex',
    {cite_method = 'natbib', wrap_text = 'none'}):gsub('%s+$', '')
end

-- {{{ Use REVTeX floats and natural-width columns for Markdown tables.
-- Crossref has already resolved the cell contents and assigned table IDs.
function Table(tbl)
  local columns = tbl.colspecs:map(function(spec) return alignments[spec[1]] end)
  local lines = pandoc.List{'\\begin{table*}'}
  if #tbl.caption.long > 0 or tbl.identifier ~= '' then
    lines:insert('\\caption{' .. latex(tbl.caption.long) .. '}')
  end
  if tbl.identifier ~= '' then
    lines:insert('\\label{' .. tbl.identifier .. '}')
  end
  lines:extend{'\\begin{ruledtabular}', '\\begin{tabular}{' .. table.concat(columns) .. '}'}

  local function append_rows(rows)
    for _, row in ipairs(rows) do
      local cells = row.cells:map(function(cell)
        assert(cell.row_span == 1, 'Row spans are unsupported in ' .. tbl.identifier)
        local content = latex(cell.contents)
        if cell.col_span > 1 then
          return ('\\multicolumn{%d}{c}{%s}'):format(cell.col_span, content)
        end
        return content
      end)
      lines:insert(table.concat(cells, ' & ') .. ' \\\\')
    end
  end

  append_rows(tbl.head.rows)
  if #tbl.head.rows > 0 then lines:insert('\\hline') end
  for _, body in ipairs(tbl.bodies) do
    append_rows(body.head)
    append_rows(body.body)
  end
  append_rows(tbl.foot.rows)

  lines:extend{'\\end{tabular}', '\\end{ruledtabular}', '\\end{table*}'}
  return pandoc.RawBlock('latex', table.concat(lines, '\n'))
end
-- }}}
