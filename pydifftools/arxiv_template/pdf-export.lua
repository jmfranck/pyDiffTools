-- REVTeX export preparation shared by the paper and Supporting Information.
local function is_reviewer_note(class)
  return class:match('^[Jj][Ff]com[%a%-]*$') or class:match('^[Rr][Ss]com[%a%-]*$')
end

local function remove_note(element)
  for _, class in ipairs(element.classes) do
    if is_reviewer_note(class) then return {} end
  end
end

local function prepare_figure(figure)
  local image = figure.content[1].content[1]
  if not image or image.t ~= 'Image' then return end
  local width = tonumber((image.attributes.width or ''):match('^([%d.]+)in$'))
  if width and width > 6.5 then
    image.attributes.width = '6.5in'
  end
  if width and width > 3.375 then
    return {pandoc.RawBlock('latex', '%% RM_ESR WIDE FIGURE'), figure}
  end
end

local function prepare_image(image)
  image.src = image.src:gsub('^Figures/(.+)%.svg$', 'pdf-figures/%1.pdf')
  return image
end

local function prepare_document(doc)
  doc.meta.figPrefix = pandoc.MetaList{'Fig.', 'Figs.'}
  doc.meta.eqnPrefix = pandoc.MetaList{'Eq.', 'Eqs.'}
  doc.meta.tblPrefix = pandoc.MetaList{'Table', 'Tables'}
  doc.meta.secPrefix = pandoc.MetaList{'Sec.', 'Sec.'}
  -- The manuscript stores one author per line in a literal YAML block.
  if pandoc.utils.type(doc.meta.author) == 'Blocks' and #doc.meta.author == 1
      and doc.meta.author[1].t == 'Para' then
    local authors = pandoc.List{pandoc.Inlines{}}
    for _, inline in ipairs(doc.meta.author[1].content) do
      if inline.t == 'SoftBreak' then
        authors:insert(pandoc.Inlines{})
      else
        authors[#authors]:insert(inline)
      end
    end
    doc.meta.author = pandoc.MetaList(authors)
  end

  local blocks = pandoc.List()
  for _, block in ipairs(doc.blocks) do
    if block.t == 'Header' and block.level == 1
        and pandoc.utils.stringify(block) == 'Supporting Information' then
      blocks:insert(pandoc.RawBlock('latex', '%% RM_ESR SUPPLEMENT'))
    elseif block.t ~= 'Header'
        or (block.level ~= 3 or block.identifier ~= '')
        and not (block.level == 1 and pandoc.utils.stringify(block) == 'References') then
      blocks:insert(block)
    end
  end
  doc.blocks = blocks
  return doc
end

return {
  {traverse = 'topdown', Div = remove_note, Span = remove_note},
  {Pandoc = prepare_document, Figure = prepare_figure, Image = prepare_image},
}
