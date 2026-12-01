-- comment_tags_margin.lua
-- PYDIFFTOOLS_SPECIAL_MARGIN_COMMENTS_FILTER
-- Supports:
--   Inline: <comment>...</comment>, <comment-left>...</comment-left>,
--           <comment-right>...</comment-right>
--   Block:  same tags wrapping block content (lists, multiple paras, etc.)
--
-- Inline output:
--   <span class="comment-pin"><span class="comment-right|left">...</span></span>
--
-- Block output:
--   <span class="comment-pin comment-pin-block" data-comment-id="cN"></span>
--   <div class="comment-overlay comment-right|left" data-comment-id="cN"> ...block content... </div>
--
-- Requires JS to position .comment-overlay.

local function raw_inline_html(el)
  if el and el.t == "RawInline" and el.format == "html" then
    return el.text:lower()
  end
  return nil
end

local function raw_block_html(el)
  if el and el.t == "RawBlock" and el.format == "html" then
    return el.text:lower()
  end
  return nil
end

local OPENERS = {
  ["<comment>"] = { side = "comment-left", close = "</comment>" },
  ["<comment-right>"] = { side = "comment-left", close = "</comment-right>" },
  ["<comment-left>"] = { side = "comment-left", close = "</comment-left>" },
}
local AUTHOR_COLORS = {}

local function author_color_style(color)
  local red = tonumber(color:sub(2, 3), 16)
  local green = tonumber(color:sub(4, 5), 16)
  local blue = tonumber(color:sub(6, 7), 16)
  local function tint(component)
    return math.floor(component * 0.13 + 255 * 0.87 + 0.5)
  end
  local background = string.format(
    "#%02x%02x%02x", tint(red), tint(green), tint(blue)
  )
  return string.format(
    "--comment-accent-color: %s; "
      .. "--comment-accent-background-color: %s; "
      .. "border-color: %s; background-color: %s;",
    color, background, color, background
  )
end

local comment_id = 0
local function next_id()
  comment_id = comment_id + 1
  return "c" .. tostring(comment_id)
end

local function make_inline_comment(side, content_inlines, spec)
  -- Emit inline comments as overlay-positioned margin bubbles so they stay in
  -- the left margin without forcing a paragraph break at the insertion point.
  local id = next_id()
  local out = pandoc.List()
  out:insert(
    pandoc.RawInline(
      "html",
      '<span class="comment-inline-break-marker comment-inline-break-before">...</span>'
    )
  )
  out:insert(
    pandoc.RawInline(
      "html",
      '<span class="comment-pin comment-pin-block" data-comment-id="' .. id .. '"></span>'
    )
  )
  out:insert(
    pandoc.Span(
      content_inlines,
      pandoc.Attr(
        "",
        { "comment-overlay", side, "comment-inline-margin", "comment-margin-left" },
        {
          ["data-comment-id"] = id,
          ["data-comment-author"] = spec and spec.author or nil,
          ["style"] = "font-size: 6pt;"
            .. (spec and spec.color
              and (" " .. author_color_style(spec.color)) or ""),
        }
      )
    )
  )
  out:insert(
    pandoc.RawInline(
      "html",
      '<span class="comment-inline-break-marker comment-inline-break-after">...</span>'
    )
  )
  return out
end

local function make_block_anchor(id)
  -- RawBlock so we don't introduce a <p> wrapper that changes spacing.
  return pandoc.RawBlock("html",
    '<span class="comment-pin comment-pin-block" data-comment-id="' .. id .. '"></span>')
end

local function make_block_overlay(side, id, content_blocks, spec)
  -- Div can contain BulletList/Para/etc. JS will position this overlay.
  return pandoc.Div(
    content_blocks,
    pandoc.Attr(
      "",
      { "comment-overlay", side, "comment-margin-left" },
      {
        ["data-comment-id"] = id,
        ["data-comment-author"] = spec and spec.author or nil,
        ["style"] = "font-size: 6pt;"
          .. (spec and spec.color
            and (" " .. author_color_style(spec.color)) or ""),
      }
    )
  )
end

local function para_like_t(block)
  return block and (block.t == "Para" or block.t == "Plain")
end

local function clone_para_like(block, inlines)
  if block.t == "Para" then
    return pandoc.Para(inlines)
  else
    return pandoc.Plain(inlines)
  end
end

local function split_inline_block_at_tag(block, tag)
  if not para_like_t(block) then
    return false, nil, nil
  end

  local tag_index = nil
  for j = 1, #block.content do
    if raw_inline_html(block.content[j]) == tag then
      tag_index = j
      break
    end
  end
  if not tag_index then
    return false, nil, nil
  end

  local before = pandoc.List()
  local after = pandoc.List()
  for j = 1, tag_index - 1 do
    before:insert(block.content[j])
  end
  for j = tag_index + 1, #block.content do
    after:insert(block.content[j])
  end

  -- Avoid creating hard visual breaks around opener/closer tags when those
  -- tags sit at line boundaries in markdown source.
  while #before > 0 and (
    before[#before].t == "SoftBreak"
    or before[#before].t == "LineBreak"
    or before[#before].t == "Space"
  ) do
    before:remove(#before)
  end
  while #after > 0 and (
    after[1].t == "SoftBreak"
    or after[1].t == "LineBreak"
    or after[1].t == "Space"
  ) do
    after:remove(1)
  end

  local before_block = nil
  local after_block = nil
  if #before > 0 then
    before_block = clone_para_like(block, before)
  end
  if #after > 0 then
    after_block = clone_para_like(block, after)
  end

  return true, before_block, after_block
end


local function split_block_at_closer(block, close_tag)
  -- Handle direct Para/Plain closer first.
  if para_like_t(block) then
    local found, before, after = split_inline_block_at_tag(block, close_tag)
    if found then
      local after_blocks = pandoc.List()
      if after then
        after_blocks:insert(after)
      end
      return true, before, after_blocks
    end
    return false, nil, pandoc.List()
  end

  -- Handle list blocks where the closer can appear inside a list item.
  -- A closing tag on the next line can be a lazy continuation of either list.
  if block.t == "BulletList" or block.t == "OrderedList" then
    local before_items = pandoc.List()
    local after_blocks = pandoc.List()

    for item_index = 1, #block.content do
      local this_item = block.content[item_index]
      local before_item_blocks = pandoc.List()

      for block_index = 1, #this_item do
        local found, before, nested_after =
          split_block_at_closer(this_item[block_index], close_tag)
        if found then
          if before then
            before_item_blocks:insert(before)
          end
          if #before_item_blocks > 0 then
            before_items:insert(before_item_blocks)
          end

          -- Once the comment closes, flatten the remaining list content back
          -- into normal blocks so we do not leak list text into body lists.
          for nested_index = 1, #nested_after do
            after_blocks:insert(nested_after[nested_index])
          end
          for k = block_index + 1, #this_item do
            after_blocks:insert(this_item[k])
          end
          for item_tail = item_index + 1, #block.content do
            for tail_block_index = 1, #block.content[item_tail] do
              after_blocks:insert(block.content[item_tail][tail_block_index])
            end
          end

          local before_block = nil
          if #before_items > 0 then
            if block.t == "OrderedList" then
              before_block = pandoc.OrderedList(before_items, block.listAttributes)
            else
              before_block = pandoc.BulletList(before_items)
            end
          end
          return true, before_block, after_blocks
        else
          before_item_blocks:insert(this_item[block_index])
        end
      end

      if #before_item_blocks > 0 then
        before_items:insert(before_item_blocks)
      end
    end

    return false, nil, pandoc.List()
  end

  return false, nil, pandoc.List()
end

-- Detect opener at block level:
--   1) RawBlock("<comment>")
--   2) anywhere inside Para/Plain as RawInline("<comment>")
-- Returns: spec, before_block_or_nil, after_block_or_nil
local function detect_block_opener(block)
  local t = raw_block_html(block)
  local spec = t and OPENERS[t] or nil
  if spec then
    return spec, nil, nil
  end

  if para_like_t(block) then
    -- Scan the paragraph once, regardless of the number of authors.
    local content = block.content
    for index = 1, #content do
      local tag = raw_inline_html(content[index])
      local opener_spec = tag and OPENERS[tag] or nil
      if opener_spec then
        local _, before, after = split_inline_block_at_tag(block, tag)
        return opener_spec, before, after
      end
    end
  end

  return nil, nil, nil
end

-- Detect closer at block level:
--   1) RawBlock("</comment>")
--   2) anywhere inside Para/Plain as RawInline("</comment>")
-- Returns: found_bool, before_block_or_nil, after_block_or_nil
local function strip_block_closer(block, close_tag)
  local t = raw_block_html(block)
  if t == close_tag then
    return true, nil, pandoc.List()
  end

  local found, before, after_blocks = split_block_at_closer(block, close_tag)
  if found then
    return true, before, after_blocks
  end

  return false, nil, pandoc.List()
end

-- Inline comments (mid-paragraph)
function Inlines(inlines)
  local out = pandoc.List()
  local i, n = 1, #inlines

  while i <= n do
    local t = raw_inline_html(inlines[i])
    local spec = t and OPENERS[t] or nil

    if not spec then
      out:insert(inlines[i])
      i = i + 1
    else
      local buf = pandoc.List()
      local j = i + 1
      local found = false

      while j <= n do
        local tj = raw_inline_html(inlines[j])
        if tj == spec.close then
          found = true
          break
        end
        buf:insert(inlines[j])
        j = j + 1
      end

      if found then
        local margin_comment = make_inline_comment(spec.side, buf, spec)
        for k = 1, #margin_comment do
          out:insert(margin_comment[k])
        end
        i = j + 1
      else
        -- unmatched: leave literal
        out:insert(inlines[i])
        i = i + 1
      end
    end
  end

  return out
end

-- Block comments (lists / multi-paragraph inside <comment> ... </comment>)
function Blocks(blocks)
  local out = pandoc.List()
  local i = 1

  while i <= #blocks do
    local spec, before_open, after_open = detect_block_opener(blocks[i])

    if not spec then
      out:insert(blocks[i])
      i = i + 1
    else
      local buf = pandoc.List()
      if after_open then
        -- Everything after the opener belongs inside the bubble body.
        buf:insert(after_open)
      end

      local j = i + 1
      local found = false
      local after_close_blocks = pandoc.List()

      while j <= #blocks do
        local is_close, before_close, after_close_candidate =
          strip_block_closer(blocks[j], spec.close)
        if is_close then
          if before_close then
            buf:insert(before_close)
          end
          found = true
          after_close_blocks = after_close_candidate
          break
        else
          buf:insert(blocks[j])
        end
        j = j + 1
      end

      if found then
        local id = next_id()
        local merged_with_inline_anchor = false

        -- If the comment opens mid-paragraph and closes before trailing prose,
        -- merge the surrounding prose back into one paragraph and place the
        -- anchor inline at the split point so there is no forced line break.
        if before_open and para_like_t(after_close_blocks[1]) then
          local merged_inlines = pandoc.List(before_open.content)
          merged_inlines:insert(
            pandoc.RawInline(
              "html",
              '<span class="comment-pin comment-pin-block" data-comment-id="'
                .. id .. '"></span>'
            )
          )
          merged_inlines:insert(pandoc.Space())
          merged_inlines:extend(after_close_blocks[1].content)
          local merged = clone_para_like(before_open, merged_inlines)
          if detect_block_opener(merged) then
            after_close_blocks[1] = merged
          else
            out:insert(merged)
            after_close_blocks:remove(1)
          end
          merged_with_inline_anchor = true
        end

        if not merged_with_inline_anchor then
          if before_open then
            out:insert(before_open)
          end
          out:insert(make_block_anchor(id))
        end
        out:insert(make_block_overlay(spec.side, id, buf, spec))

        -- {{{ Rescan text extracted after the closer for another opener.
        -- Pandoc can put the closer, manuscript prose, and the next opener
        -- in the same paragraph or list item. Reuse the closer's slot.
        local closer_type = blocks[j].t
        for index = #after_close_blocks, 1, -1 do
          local trailing = after_close_blocks[index]
          if trailing.t == "Plain"
            and (closer_type == "BulletList" or closer_type == "OrderedList") then
            trailing = pandoc.Para(trailing.content)
          end
          if index == #after_close_blocks then
            blocks[j] = trailing
          else
            blocks:insert(j, trailing)
          end
        end
        i = #after_close_blocks > 0 and j or j + 1
        -- }}}
      else
        -- unmatched opener: preserve original block
        out:insert(blocks[i])
        i = i + 1
      end
    end
  end

  return out
end

function Div(el)
  for index, class_name in ipairs(el.classes) do
    local author, side = class_name:match("^([A-Za-z][A-Za-z])com%-(left)$")
    if not author then
      author, side = class_name:match("^([A-Za-z][A-Za-z])com%-(right)$")
    end
    if not author then
      author = class_name:match("^([A-Za-z][A-Za-z])com$")
      side = "right"
    end
    author = author and author:upper() or nil
    local color = author and AUTHOR_COLORS[author] or nil
    if color then
      el.classes[index] = "comment-" .. side
      local style = el.attributes.style or ""
      if #style > 0 and not style:match(";%s*$") then
        style = style .. ";"
      end
      el.attributes.style = style .. author_color_style(color)
      el.attributes["data-comment-author"] = author
    end
  end
  return el
end

function Pandoc(doc)
  for key, value in pairs(doc.meta) do
    local initials = tostring(key):match("^([A-Za-z][A-Za-z])color$")
    local color = pandoc.utils.stringify(value)
    if initials and color:match("^#%x%x%x%x%x%x$") then
      initials = initials:upper()
      color = color:lower()
      AUTHOR_COLORS[initials] = color
      for _, suffix in ipairs({"com", "com-left", "com-right"}) do
        local tag = "<" .. initials:lower() .. suffix .. ">"
        OPENERS[tag] = {
          side = "comment-left",
          close = "</" .. initials:lower() .. suffix .. ">",
          color = color,
          author = initials,
        }
      end
    end
  end
  return doc:walk({ Inlines = Inlines, Blocks = Blocks, Div = Div })
end

-- Initialize authors before walking comments, without an implicit first walk.
return {{ Pandoc = Pandoc }}
