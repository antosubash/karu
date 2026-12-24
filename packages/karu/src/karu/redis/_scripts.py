"""Atomic Lua scripts for RedisCacheStore."""

from __future__ import annotations

__all__ = [
    "ADD_SCRIPT",
    "CAS_SCRIPT",
    "INCR_SCRIPT",
    "INCR_WINDOW_SCRIPT",
    "RELEASE_LOCK_SCRIPT",
    "SESSION_INVALIDATE_SCRIPT",
    "SESSION_WRITE_SCRIPT",
    "TOUCH_SCRIPT",
]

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

INCR_WINDOW_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
local now = tonumber(ARGV[1])
local ttl = tonumber(ARGV[2])
local count = 0
local reset_at = 0
if raw then
  local ok, env = pcall(cjson.decode, raw)
  if ok and type(env) == 'table' and type(env['v']) == 'table' then
    local c = env['v']['count']
    local r = env['v']['reset_at']
    if type(c) == 'number' and type(r) == 'number' and r > now then
      count = c
      reset_at = r
    end
  end
end
if reset_at == 0 then
  reset_at = now + ttl
end
count = count + 1
local ts = string.format('%.17g', reset_at)
local payload = '{"v":{"count":' .. string.format('%d', count) .. ',"reset_at":' .. ts
  .. '},"e":' .. ts .. ',"s":null}'
local px = math.ceil((reset_at - now) * 1000)
if px < 1 then px = 1 end
redis.call('SET', KEYS[1], payload, 'PX', px)
return { count, string.format('%.6f', reset_at) }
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

TOUCH_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
if not raw then return 0 end
local ok, env = pcall(cjson.decode, raw)
if not ok or type(env) ~= 'table' then
  redis.call('DEL', KEYS[1])
  return 0
end
local now = tonumber(ARGV[1])
local limit = env['s']
if limit == nil or limit == cjson.null then limit = env['e'] end
if limit ~= nil and limit ~= cjson.null and tonumber(limit) <= now then
  redis.call('DEL', KEYS[1])
  return 0
end
local px = tonumber(ARGV[2])
if px < 0 then
  redis.call('DEL', KEYS[1])
  return 1
end
if ARGV[3] == '' then
  env['e'] = cjson.null
else
  env['e'] = tonumber(ARGV[3])
end
env['s'] = cjson.null
local encoded = cjson.encode(env)
if px > 0 then
  redis.call('SET', KEYS[1], encoded, 'PX', px)
else
  redis.call('SET', KEYS[1], encoded)
end
return 1
"""

# KEYS[2] is a sorted set of the user's session ids, scored by expiry in ms, so expired ids are
# dropped on the next login instead of piling up.
SESSION_WRITE_SCRIPT = """
local px = tonumber(ARGV[2])
if ARGV[4] == 'XX' and redis.call('EXISTS', KEYS[1]) == 0 then
  return 0
end
redis.call('SET', KEYS[1], ARGV[1], 'PX', px)
if KEYS[2] then
  local time = redis.call('TIME')
  local now = time[1] * 1000 + math.floor(time[2] / 1000)
  redis.call('ZREMRANGEBYSCORE', KEYS[2], '-inf', now)
  redis.call('ZADD', KEYS[2], now + px, ARGV[3])
  if redis.call('PTTL', KEYS[2]) < px then
    redis.call('PEXPIRE', KEYS[2], px)
  end
end
return 1
"""

# Deletes only sessions that still belong to the user: a session can have changed hands.
SESSION_INVALIDATE_SCRIPT = """
local removed = 0
for _, id in ipairs(redis.call('ZRANGE', KEYS[1], 0, -1)) do
  local key = ARGV[1] .. id
  local raw = redis.call('GET', key)
  local ok, session = pcall(cjson.decode, raw or '')
  if ok and type(session) == 'table' and session.u == ARGV[2] then
    removed = removed + redis.call('DEL', key)
  end
end
redis.call('DEL', KEYS[1])
return removed
"""
