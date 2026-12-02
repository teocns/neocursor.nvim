-- Spec for `hint_keys`: the key names in the hint chrome. Run from the repo root:
--   nvim --headless -u NONE -c "luafile test/hint_keys_spec.lua"
--
-- Display only — the mapping is map_tab / your own keymap. Covered: the default
-- path still advertises <Tab> / <Esc> on every surface (edit label in both its
-- "accept" and "jump" states, and the prediction pill), and a custom table
-- renames all of them, through the real init.lua → preview path.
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
-- "python3" doesn't exist on Windows; the canned sidecar is stdlib-only
local sidecar = { vim.fn.executable("python3") == 1 and "python3" or "python", root .. "/test/fake_sidecar.py" }
local scratch = root .. "/test/spec_scratch_hint_keys.py"
vim.cmd("edit " .. scratch) -- named file, normal buftype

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
-- every virt_text in the buffer, flattened: the label and the pill both live here
local function chrome()
  local out = {}
  for _, ns in pairs(vim.api.nvim_get_namespaces()) do
    for _, m in ipairs(vim.api.nvim_buf_get_extmarks(0, ns, 0, -1, { details = true })) do
      local t = ""
      for _, chunk in ipairs(m[4].virt_text or {}) do t = t .. chunk[1] end
      if t:find("neocursor ·", 1, true) or t:find("→", 1, true) then out[#out + 1] = vim.trim(t) end
    end
  end
  return table.concat(out, " ")
end
local function has(s) return chrome():find(s, 1, true) ~= nil end

-- One round: suggestion → label (accept) → accept → label (jump) → jump →
-- accept → prediction pill. `acc`/`dis` are the names the chrome should print.
local function round(tag, acc, dis)
  vim.api.nvim_buf_set_lines(0, 0, -1, false, { "line1 = 1", "line2 = 2", "line3 = 3", "line4 = 4", "line5 = 5" })
  vim.api.nvim_win_set_cursor(0, { 1, 0 })
  later(300, function() vim.api.nvim_input("x") end)
  later(320, function()
    poll(nc.has_suggestion, 3000, function()
      later(60, function()
        check(tag .. ": edit label names accept + dismiss", has(acc .. " accept · " .. dis .. " dismiss"), true)
        nc.accept() -- apply edit 1; edit 2 is shown away from the cursor
        later(120, function()
          check(tag .. ": label switches to jump", has(acc .. " jump · " .. dis .. " dismiss"), true)
          nc.accept() -- jump to edit 2
          later(120, function()
            nc.accept() -- apply edit 2; the chain ends in a prediction
            later(150, function()
              check(tag .. ": prediction pill names the key", has(acc .. " → L2"), true)
              vim.api.nvim_input("<Esc>")
            end)
          end)
        end)
      end)
    end, function()
      check(tag .. ": suggestion arrives", false, true)
      vim.api.nvim_input("<Esc>")
    end)
  end)
  feed("A")
end

nc.setup({ debounce = 30, map_tab = false, sidecar_cmd = sidecar })
round("default", "<Tab>", "<Esc>")
nc.stop() -- fresh sidecar + config for the second round
-- Let the old job's on_exit run before restarting: it clears state.job without
-- checking which job exited, so firing after setup() would orphan the new one.
vim.wait(500, function() return false end)
nc.setup({ debounce = 30, map_tab = false, sidecar_cmd = sidecar, hint_keys = { accept = "<C-y>", dismiss = "<C-x>" } })
round("custom", "<C-y>", "<C-x>")

check("every round ran", ran, 6) -- a round that never fires must not pass silently
vim.fn.delete(scratch)
io.stdout:write(failed == 0 and "\nall ok\n" or ("\n" .. failed .. " FAILURES\n"))
vim.cmd(failed == 0 and "qa!" or "cq!")
