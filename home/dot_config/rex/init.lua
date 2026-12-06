-- Rex terminal multiplexer configuration (~/.config/rex/init.lua)
-- Managed by Groundwork via chezmoi. Put machine-local overrides in
-- ~/.config/rex/local.lua (loaded automatically when present) so chezmoi
-- diffs stay clean.
--
-- Apply changes to a running Rex server with:
--   rex config reload
--
-- Shared Groundwork contract and OS conventions:
--   core/docs/rex.md (https://github.com/jasondockery/groundwork-core/blob/main/docs/rex.md)
-- Upstream documentation:
--   https://www.superlogical.com/rex
--
-- Keep personal secrets, MagicDNS hostnames, Tailscale IP addresses,
-- SSH keys, and account identifiers out of tracked templates.

local xdg_config = os.getenv("XDG_CONFIG_HOME")
local home = os.getenv("HOME")
local config_root = (xdg_config and xdg_config ~= "") and xdg_config or (home and (home .. "/.config"))
if config_root then
  local local_override = config_root .. "/rex/local.lua"
  local f = io.open(local_override, "r")
  if f then
    f:close()
    dofile(local_override)
  end
end
