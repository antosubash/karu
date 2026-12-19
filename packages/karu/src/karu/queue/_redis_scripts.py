"""Atomic Lua scripts for RedisDriver."""

from __future__ import annotations

__all__ = [
    "ACK_SCRIPT",
    "POP_SCRIPT",
    "PUSH_SCRIPT",
    "RELEASE_SCRIPT",
]

# KEYS: [payload_key, ready_list, delayed_zset]
# ARGV: [job_id, payload_json, available_at_str, now_str]
PUSH_SCRIPT = """
redis.call('SET', KEYS[1], ARGV[2])
local available_at = tonumber(ARGV[3])
local now = tonumber(ARGV[4])
if available_at <= now then
  redis.call('RPUSH', KEYS[2], ARGV[1])
else
  redis.call('ZADD', KEYS[3], available_at, ARGV[1])
end
return 1
"""

# KEYS: [ready_list, delayed_zset, reserved_zset]
# ARGV: [now_str, stale_str, payload_prefix]
POP_SCRIPT = """
local now = tonumber(ARGV[1])
local stale = tonumber(ARGV[2])
local prefix = ARGV[3]

local due = redis.call('ZRANGEBYSCORE', KEYS[2], '-inf', now)
if #due > 0 then
  for i = 1, #due do
    redis.call('RPUSH', KEYS[1], due[i])
  end
  redis.call('ZREM', KEYS[2], unpack(due))
end

local expired = redis.call('ZRANGEBYSCORE', KEYS[3], '-inf', stale)
if #expired > 0 then
  for i = 1, #expired do
    redis.call('RPUSH', KEYS[1], expired[i])
  end
  redis.call('ZREM', KEYS[3], unpack(expired))
end

while true do
  local job_id = redis.call('LPOP', KEYS[1])
  if not job_id then
    return false
  end
  local pkey = prefix .. job_id
  local raw = redis.call('GET', pkey)
  if raw then
    local ok, data = pcall(cjson.decode, raw)
    if ok and type(data) == 'table' then
      local attempts = tonumber(data['attempts'] or 0) + 1
      data['attempts'] = attempts
      raw = cjson.encode(data)
      redis.call('SET', pkey, raw)
    end
    redis.call('ZADD', KEYS[3], now, job_id)
    return { job_id, raw }
  end
end
"""

# KEYS: [reserved_zset, payload_key]
# ARGV: [job_id]
ACK_SCRIPT = """
redis.call('ZREM', KEYS[1], ARGV[1])
redis.call('DEL', KEYS[2])
return 1
"""

# KEYS: [reserved_zset, ready_list, delayed_zset, payload_key]
# ARGV: [job_id, updated_payload, available_at_str, now_str]
RELEASE_SCRIPT = """
redis.call('ZREM', KEYS[1], ARGV[1])
redis.call('SET', KEYS[4], ARGV[2])
local available_at = tonumber(ARGV[3])
local now = tonumber(ARGV[4])
if available_at <= now then
  redis.call('RPUSH', KEYS[2], ARGV[1])
else
  redis.call('ZADD', KEYS[3], available_at, ARGV[1])
end
return 1
"""
