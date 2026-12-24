"""Atomic Lua scripts for the Redis cache and session stores."""

from __future__ import annotations

__all__ = [
    "INCR_SCRIPT",
    "INCR_WINDOW_SCRIPT",
    "RELEASE_LOCK_SCRIPT",
    "SESSION_INVALIDATE_SCRIPT",
    "SESSION_WRITE_SCRIPT",
    "SWAP_SCRIPT",
    "TOUCH_SCRIPT",
]

# Set the key only if it still holds exactly the text that was read ('' for a missing key).
# An empty new text deletes it.
SWAP_SCRIPT = """
if (redis.call('GET', KEYS[1]) or '') ~= ARGV[1] then return 0 end
if ARGV[2] == '' then
  redis.call('DEL', KEYS[1])
elseif ARGV[3] ~= '0' then
  redis.call('SET', KEYS[1], ARGV[2], 'PX', ARGV[3])
else
  redis.call('SET', KEYS[1], ARGV[2])
end
return 1
"""

# Rewrite only the expiry after the value: cjson would change empty lists and large integers.
# Returns -1 for an entry in another layout, such as one that an older version wrote.
TOUCH_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
if not raw then return 0 end
local head, e, s = string.match(raw, '^(.*),"e":([^,]*),"s":([^,}]*)}$')
if not head then return -1 end
local limit = tonumber(s) or tonumber(e)
if limit and limit <= tonumber(ARGV[1]) then return 0 end
local payload = head .. ',"e":' .. ARGV[2] .. ',"s":null}'
if ARGV[3] ~= '0' then
  redis.call('SET', KEYS[1], payload, 'PX', ARGV[3])
else
  redis.call('SET', KEYS[1], payload)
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

# Lua numbers are doubles, so '%.17g' keeps integers exact up to 2^53 (cjson keeps 14 digits).
INCR_SCRIPT = """
local raw = redis.call('GET', KEYS[1])
local delta = tonumber(ARGV[1])
local now = tonumber(ARGV[2])
local value, e, s = 0, cjson.null, cjson.null
if raw then
  local ok, env = pcall(cjson.decode, raw)
  if ok and type(env) == 'table' and env['v'] ~= nil then
    local limit = env['s']
    if limit == nil or limit == cjson.null then limit = env['e'] end
    if limit == nil or limit == cjson.null or tonumber(limit) > now then
      e, s = env['e'], env['s']
      if type(env['v']) == 'number' then
        value = env['v']
      elseif env['v'] ~= cjson.null then
        return redis.error_reply('Cannot increment non-numeric value')
      end
    end
  end
end
local function num(n)
  if type(n) ~= 'number' then return 'null' end
  return string.format('%.17g', n)
end
local text = num(value + delta)
local payload = '{"v":' .. text .. ',"e":' .. num(e) .. ',"s":' .. num(s) .. '}'
local pttl = redis.call('PTTL', KEYS[1])
if pttl > 0 then
  redis.call('SET', KEYS[1], payload, 'PX', pttl)
else
  redis.call('SET', KEYS[1], payload)
end
return text
"""

RELEASE_LOCK_SCRIPT = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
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
