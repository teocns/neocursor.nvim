-- Spec for `filter` and `hide()`. Run from the repo root:
--   nvim --headless -u NONE -c "luafile test/filter_spec.lua"
--
-- Both exist for UI conflicts (a completion menu over the ghost text), not for
-- user intent, so the property that matters is that neither files a rejection:
-- the model must never hear "no" and the mute counter must not move. Default
-- path: with no filter configured, suggestions arrive exactly as before.
local root = vim.fn.fnamemodify(debug.getinfo(1, "S").source:sub(2), ":h:h")
vim.opt.rtp:prepend(root)
vim.opt.swapfile = false
io.stdout:setvbuf("no")

local failed, ran = 0, 0
local function check(desc, got, want)
  ran = ran + 1
  local ok = vim.deep_equal(got, want)
  if not ok then failed = failed + 1 end
  io.stdout:write(("%s %s%s\n"):format(ok and "ok  " or "FAIL", desc,
    ok and "" or ("  got=" .. vim.inspect(got) .. "  want=" .. vim.inspect(want))))
end

local nc = require("neocursor")
local allow = true
local filter_mode = "fn" -- "fn" | "error"
nc.setup({
  debounce = 30,
  filter = function()
    if filter_mode == "error" then error("boom") end
    return allow
  end,
  -- "python3" doesn't exist on Windows; the canned sidecar is stdlib-only
  sidecar_cmd = { vim.fn.executable("python3") == 1 and "python3" or "python", root .. "/test/fake_sidecar.py" },
})

vim.cmd("edit " .. root .. "/test/spec_scratch_filter.py") -- named file, normal buftype
vim.api.nvim_buf_set_lines(0, 0, -1, false, { "line1 = 1", "line2 = 2", "line3 = 3", "line4 = 4", "line5 = 5" })

local function feed(keys) -- blocking: runs the insert session until <Esc>
  vim.api.nvim_feedkeys(vim.api.nvim_replace_termcodes(keys, true, false, true), "x!", false)
end
local function later(ms, fn) vim.defer_fn(fn, ms) end
local function poll(cond, timeout_ms, on_ok, on_fail)
  local waited = 0
  local function tick()
    if cond() then return on_ok() end
    waited = waited + 20
    if waited >= timeout_ms then return on_fail() end
    later(20, tick)
  end
  tick()
end
local function count_log(prefix)
  local n = 0
  for _, l in ipairs(nc._log_lines()) do
    if l:find(prefix, 1, true) then n = n + 1 end
  end
  return n
end

-- Round 1: gate closed → typing produces nothing.
allow = false
later(300, function() vim.api.nvim_input("x") end)
later(1200, function()
  check("closed filter: no suggestion", nc.has_suggestion(), false)
  vim.api.nvim_input("<Esc>")
end)
feed("A")

-- Round 2: gate open → suggestion arrives (the same path as no filter at all).
allow = true
later(300, function() vim.api.nvim_input("y") end)
later(320, function()
  poll(nc.has_suggestion, 3000, function()
    check("open filter: suggestion arrives", true, true)
    vim.api.nvim_input("<Esc>")
  end, function()
    check("open filter: suggestion arrives", false, true)
    vim.api.nvim_input("<Esc>")
  end)
end)
feed("A")

-- Round 3: hide() clears the suggestion and files no rejection.
local dismiss_before = count_log("DISMISS")
later(300, function() vim.api.nvim_input("z") end)
later(320, function()
  poll(nc.has_suggestion, 3000, function()
    nc.hide()
    check("hide() clears the suggestion", nc.has_suggestion(), false)
    check("hide() files no rejection", count_log("DISMISS"), dismiss_before)
    vim.api.nvim_input("<Esc>") -- nothing pending any more, so <Esc> rejects nothing
  end, function()
    check("hide(): suggestion to hide", false, true)
    vim.api.nvim_input("<Esc>")
  end)
end)
feed("A")

-- Round 4: an erroring filter fails open instead of silencing the plugin.
filter_mode = "error"
later(300, function() vim.api.nvim_input("w") end)
later(320, function()
  poll(nc.has_suggestion, 3000, function()
    check("erroring filter fails open", true, true)
    vim.api.nvim_input("<Esc>")
  end, function()
    check("erroring filter fails open", false, true)
    vim.api.nvim_input("<Esc>")
  end)
end)
feed("A")

check("every round ran", ran, 5) -- a round that never fires must not pass silently
vim.fn.delete(root .. "/test/spec_scratch_filter.py")
io.stdout:write(failed == 0 and "\nall ok\n" or ("\n" .. failed .. " FAILURES\n"))
vim.cmd(failed == 0 and "qa!" or "cq!")
