"""Atomic Lua scripts for RedisCacheStore."""

from __future__ import annotations

__all__ = ["ADD_SCRIPT", "CAS_SCRIPT", "INCR_SCRIPT", "RELEASE_LOCK_SCRIPT"]

ADD_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
local now = tonumber(ARGV[3])
if raw then
  local ok, env = pcall(cjson.decode, raw)
  if ok and type(env) == 'table' then
    local limit = env['s']
    if limit == nil or limit == cjson.null then limit = env['e'] end
    if limit == nil or limit == cjson.null or tonumber(limit) > now then
      return 0
    end
  else
    return 0
  end
end
local px = tonumber(ARGV[2])
if px and px > 0 then
  redis.call('SET', KEYS[1], ARGV[1], 'PX', px)
else
  redis.call('SET', KEYS[1], ARGV[1])
end
return 1
"""

CAS_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
local now = tonumber(ARGV[4])
local cur_exists = false
local cur_val = nil
if raw then
  local ok, env = pcall(cjson.decode, raw)
  if ok and type(env) == 'table' then
    local limit = env['s']
    if limit == nil or limit == cjson.null then limit = env['e'] end
    if limit == nil or limit == cjson.null or tonumber(limit) > now then
      cur_exists = true
      cur_val = env['v']
    end
  end
end
local function deep_eq(a, b)
  if a == b then return true end
  if type(a) ~= 'table' or type(b) ~= 'table' then return false end
  for k, v in pairs(a) do
    if not deep_eq(v, b[k]) then return false end
  end
  for k, _ in pairs(b) do
    if a[k] == nil then return false end
  end
  return true
end
local expected = cjson.decode(ARGV[1])
local matched = (not cur_exists and expected == cjson.null)
  or (cur_exists and deep_eq(cur_val, expected))
if not matched then return 0 end
local px = tonumber(ARGV[3])
if px and px > 0 then
  redis.call('SET', KEYS[1], ARGV[2], 'PX', px)
else
  redis.call('SET', KEYS[1], ARGV[2])
end
return 1
"""

INCR_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
local delta = tonumber(ARGV[1])
local now = tonumber(ARGV[2])
local env = { v = 0, e = cjson.null, s = cjson.null }
if raw then
  local ok, decoded = pcall(cjson.decode, raw)
  if ok and type(decoded) == 'table' then
    local limit = decoded['s']
    if limit == nil or limit == cjson.null then limit = decoded['e'] end
    if limit == nil or limit == cjson.null or tonumber(limit) > now then
      if type(decoded['v']) ~= 'number' then
        return { err = 'Cannot increment non-numeric value' }
      end
      env = decoded
    end
  end
end
local next_val = env['v'] + delta
env['v'] = next_val
local pttl = redis.call('PTTL', KEYS[1])
if pttl and pttl > 0 then
  redis.call('SET', KEYS[1], cjson.encode(env), 'PX', pttl)
else
  redis.call('SET', KEYS[1], cjson.encode(env))
end
return tostring(next_val)
"""

RELEASE_LOCK_SCRIPT = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""
