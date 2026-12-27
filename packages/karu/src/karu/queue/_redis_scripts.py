"""Atomic owner-checked Lua scripts for RedisDriver (preserves raw JSON payloads)."""

from __future__ import annotations

__all__ = [
    "ACK_SCRIPT",
    "CLEAR_SCRIPT",
    "FAIL_SCRIPT",
    "POP_SCRIPT",
    "PUSH_SCRIPT",
    "RELEASE_SCRIPT",
    "RENEW_SCRIPT",
    "WAITING_SCRIPT",
]

# Adds all jobs of one call, or none of them if the client sends the call again.
# KEYS: [pushed_key, attempts_hash, queue_names_set], then for each job
#       [payload_key, ready_list, delayed_zset]
# ARGV: [now_str], then for each job [job_id, payload_json, available_at_str, attempts_str,
#       queue_name]
PUSH_SCRIPT = """
if not redis.call('SET', KEYS[1], '1', 'NX', 'EX', 60) then
  return 0
end
local now = tonumber(ARGV[1])
local key = 4
for arg = 2, #ARGV, 5 do
  local job_id = ARGV[arg]
  redis.call('SADD', KEYS[3], ARGV[arg + 4])
  redis.call('SET', KEYS[key], ARGV[arg + 1])
  if (tonumber(ARGV[arg + 3]) or 0) > 0 then
    redis.call('HSET', KEYS[2], job_id, ARGV[arg + 3])
  else
    redis.call('HDEL', KEYS[2], job_id)
  end
  local available_at = tonumber(ARGV[arg + 2])
  if available_at <= now then
    redis.call('RPUSH', KEYS[key + 1], job_id)
  else
    redis.call('ZADD', KEYS[key + 2], available_at, job_id)
  end
  key = key + 3
end
return 1
"""

# Returns since when the first job of each kind waits, or an empty string: the first ready job, the
# first delayed one, and when the first reservation was made. It forgets the name of an empty queue.
# A ready job without a payload is done already, and one that can't be read has no time: the next
# one counts instead.
# KEYS: [ready_list, delayed_zset, reserved_zset, owners_hash, queue_names_set]
# ARGV: [payload_prefix, queue_name]
WAITING_SCRIPT = """
local ready = redis.call('LRANGE', KEYS[1], 0, 99)
local since = false
for i = 1, #ready do
  local raw = redis.call('GET', ARGV[1] .. ready[i])
  if raw then
    -- A push that was sent twice can leave a ready copy of a job that a worker runs.
    since = string.match(redis.call('HGET', KEYS[4], ready[i]) or '', '^lapsed:(.+)$')
    if not since then
      local readable, job = pcall(cjson.decode, raw)
      local available_at = readable and type(job) == 'table' and tonumber(job['available_at'])
      since = available_at and string.format('%.17g', available_at)
    end
  end
  if since then break end
end
local delayed = redis.call('ZRANGE', KEYS[2], 0, 0, 'WITHSCORES')
local reserved = redis.call('ZRANGE', KEYS[3], 0, 0, 'WITHSCORES')
if #ready == 0 and #delayed == 0 and #reserved == 0 then
  redis.call('SREM', KEYS[5], ARGV[2])
end
return { since or '', delayed[2] or '', reserved[2] or '' }
"""

# KEYS: [ready_list, delayed_zset, reserved_zset, owners_hash, attempts_hash]
# ARGV: [now_str, stale_str, payload_prefix, owner_token]
POP_SCRIPT = """
local now = tonumber(ARGV[1])
local stale = tonumber(ARGV[2])
local prefix = ARGV[3]
local owner = ARGV[4]

-- Bounded, so that one pop never blocks Redis for long; the next pops move the rest.
local due = redis.call('ZRANGEBYSCORE', KEYS[2], '-inf', now, 'LIMIT', 0, 500)
for i = 1, #due do
  redis.call('RPUSH', KEYS[1], due[i])
  redis.call('ZREM', KEYS[2], due[i])
end

-- In place of a worker's token, the owner of a lapsed job is the time of its lapse.
local expired = redis.call('ZRANGEBYSCORE', KEYS[3], '-inf', stale, 'WITHSCORES', 'LIMIT', 0, 500)
for i = 1, #expired, 2 do
  local lapsed_at = tonumber(expired[i + 1]) + now - stale
  redis.call('RPUSH', KEYS[1], expired[i])
  redis.call('HSET', KEYS[4], expired[i], string.format('lapsed:%.17g', lapsed_at))
  redis.call('ZREM', KEYS[3], expired[i])
end

while true do
  local job_id = redis.call('LPOP', KEYS[1])
  if not job_id then
    return false
  end
  local pkey = prefix .. job_id
  local raw = redis.call('GET', pkey)
  if raw then
    local attempts = redis.call('HINCRBY', KEYS[5], job_id, 1)
    redis.call('ZADD', KEYS[3], now, job_id)
    redis.call('HSET', KEYS[4], job_id, owner)
    return { job_id, raw, tostring(attempts) }
  end
  redis.call('HDEL', KEYS[4], job_id)
  redis.call('HDEL', KEYS[5], job_id)
end
"""

# The client sends a script again when the reply is lost. Like PUSH, ACK and FAIL set a key of
# their own call for a minute, so that the second run doesn't look like a lapsed reservation.

# KEYS: [reserved_zset, owners_hash, attempts_hash, payload_key, settled_key]
# ARGV: [job_id, owner_token]
ACK_SCRIPT = """
if redis.call('HGET', KEYS[2], ARGV[1]) ~= ARGV[2] then
  return redis.call('EXISTS', KEYS[5])
end
redis.call('ZREM', KEYS[1], ARGV[1])
redis.call('HDEL', KEYS[2], ARGV[1])
redis.call('HDEL', KEYS[3], ARGV[1])
redis.call('DEL', KEYS[4])
redis.call('SET', KEYS[5], '1', 'EX', 60)
return 1
"""

# KEYS: [ready_list, delayed_zset, reserved_zset, owners_hash, attempts_hash]
# ARGV: [stale_str, payload_prefix, limit_str]
# Returns how many jobs were looked at (``limit`` when there may be more) and how many deleted.
CLEAR_SCRIPT = """
local limit = tonumber(ARGV[3])
local ids = redis.call('LRANGE', KEYS[1], 0, limit - 1)
redis.call('LTRIM', KEYS[1], #ids, -1)
local sources = {{KEYS[2], '+inf'}, {KEYS[3], ARGV[1]}}
for _, source in ipairs(sources) do
  local found = redis.call('ZRANGEBYSCORE', source[1], '-inf', source[2], 'LIMIT', 0, limit - #ids)
  for _, id in ipairs(found) do
    redis.call('ZREM', source[1], id)
    ids[#ids + 1] = id
  end
end
local deleted = 0
for _, id in ipairs(ids) do
  redis.call('HDEL', KEYS[4], id)
  redis.call('HDEL', KEYS[5], id)
  deleted = deleted + redis.call('DEL', ARGV[2] .. id)
end
return { #ids, deleted }
"""

# KEYS: [reserved_zset, owners_hash]
# ARGV: [job_id, owner_token, now_str]
RENEW_SCRIPT = """
if redis.call('HGET', KEYS[2], ARGV[1]) ~= ARGV[2] then
  return 0
end
redis.call('ZADD', KEYS[1], ARGV[3], ARGV[1])
return 1
"""

# KEYS: [reserved_zset, owners_hash, ready_list, delayed_zset, payload_key, attempts_hash]
# ARGV: [job_id, owner_token, updated_payload, available_at_str, now_str, attempts_str]
RELEASE_SCRIPT = """
if redis.call('HGET', KEYS[2], ARGV[1]) ~= ARGV[2] then
  return 0
end
redis.call('ZREM', KEYS[1], ARGV[1])
redis.call('HDEL', KEYS[2], ARGV[1])
redis.call('SET', KEYS[5], ARGV[3])
redis.call('HSET', KEYS[6], ARGV[1], ARGV[6])
local available_at = tonumber(ARGV[4])
local now = tonumber(ARGV[5])
if available_at <= now then
  redis.call('RPUSH', KEYS[3], ARGV[1])
else
  redis.call('ZADD', KEYS[4], available_at, ARGV[1])
end
return 1
"""

# KEYS: [reserved_zset, owners_hash, attempts_hash, payload_key, settled_key, failed_hash,
#        failed_times_zset]
# ARGV: [job_id, owner_token, fail_uuid, failed_json, failed_at]
FAIL_SCRIPT = """
if redis.call('HGET', KEYS[2], ARGV[1]) ~= ARGV[2] then
  return redis.call('EXISTS', KEYS[5])
end
redis.call('ZREM', KEYS[1], ARGV[1])
redis.call('HDEL', KEYS[2], ARGV[1])
redis.call('HDEL', KEYS[3], ARGV[1])
redis.call('DEL', KEYS[4])
redis.call('SET', KEYS[5], '1', 'EX', 60)
redis.call('HSET', KEYS[6], ARGV[3], ARGV[4])
redis.call('ZADD', KEYS[7], ARGV[5], ARGV[3])
return 1
"""
