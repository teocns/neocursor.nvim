-- Spec: restarting the sidecar (stop() then setup()/start() straight away)
-- leaves the new sidecar running. Run from the repo root:
--   nvim --headless -u NONE -c "luafile test/restart_spec.lua"
--
-- The old job's on_exit fires after the new job has started. It must not
-- clear the new job, and a stop() is not a "sidecar exited during startup".
-- Reported in #16, which had to work around it with a vim.wait.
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

local errors = {}
local notify = vim.notify
vim.notify = function(msg, level)
  if level == vim.log.levels.ERROR then table.insert(errors, msg) end
  return notify(msg, level)
end

local nc = require("neocursor")
-- "python3" doesn't exist on Windows; the canned sidecar is stdlib-only
local sidecar = { vim.fn.executable("python3") == 1 and "python3" or "python", root .. "/test/fake_sidecar.py" }
local function count(prefix)
  local n = 0
  for _, l in ipairs(nc._log_lines()) do
    if l:find(prefix, 1, true) then n = n + 1 end
  end
  return n
end

nc.setup({ debounce = 30, sidecar_cmd = sidecar })
nc.start()
check("first sidecar comes up", vim.wait(10000, function() return count("SIDECAR ready") >= 1 end, 20), true)

-- Restart with no pause: exactly what a config reload or a spec does.
nc.stop()
nc.setup({ debounce = 30, sidecar_cmd = sidecar })
nc.start()
check("second sidecar comes up", vim.wait(10000, function() return count("SIDECAR ready") >= 2 end, 20), true)

-- Give the first job's on_exit every chance to land, then look again.
vim.wait(1500, function() return false end, 50)
check("the new sidecar is still the live job", count("SIDECAR exited"), 0)
check("a stop() is not reported as a startup failure", errors, {})

-- And it still serves: a request gets a suggestion back.
local scratch = root .. "/test/spec_scratch_restart.py"
vim.cmd("edit " .. scratch)
vim.api.nvim_buf_set_lines(0, 0, -1, false, { "line1 = 1", "line2 = 2", "line3 = 3" })
local got = false
vim.defer_fn(function() vim.api.nvim_input("x") end, 300)
vim.defer_fn(function()
  got = vim.wait(3000, nc.has_suggestion, 20)
  vim.api.nvim_input("<Esc>")
end, 320)
vim.api.nvim_feedkeys(vim.api.nvim_replace_termcodes("A", true, false, true), "x!", false)
check("the restarted sidecar answers requests", got, true)

check("every check ran", ran, 5) -- a step that never fires must not pass silently
nc.stop()
vim.fn.delete(scratch)
io.stdout:write(failed == 0 and "\nall ok\n" or ("\n" .. failed .. " FAILURES\n"))
vim.cmd(failed == 0 and "qa!" or "cq!")
