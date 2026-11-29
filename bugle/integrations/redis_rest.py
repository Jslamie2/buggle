"""Small Upstash Redis REST adapter; no persistent Redis client is required."""
import json

import requests

from config import UPSTASH_REDIS_REST_TOKEN, UPSTASH_REDIS_REST_URL


class RedisUnavailable(RuntimeError):
    """Raised when the configured Redis REST service cannot be reached."""


class RedisRest:
    def __init__(self, url=None, token=None, timeout=5):
        self.url = (url if url is not None else UPSTASH_REDIS_REST_URL).rstrip("/")
        self.token = token if token is not None else UPSTASH_REDIS_REST_TOKEN
        self.timeout = timeout

    @property
    def available(self):
        return bool(self.url and self.token)

    def execute(self, *command):
        if not self.available:
            raise RedisUnavailable("Upstash Redis REST is not configured")
        try:
            response = requests.post(
                self.url,
                headers={"Authorization": f"Bearer {self.token}"},
                json=list(command),
                timeout=self.timeout,
            )
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise RedisUnavailable("Upstash Redis REST request failed") from exc
        if payload.get("error"):
            raise RedisUnavailable("Upstash Redis command failed")
        return payload.get("result")

    def set(self, key, value, ttl=None, only_if_absent=False):
        command = ["SET", key, json.dumps(value, separators=(",", ":"))]
        if ttl is not None:
            command.extend(["EX", int(ttl)])
        if only_if_absent:
            command.append("NX")
        return self.execute(*command)

    def get(self, key):
        value = self.execute("GET", key)
        return json.loads(value) if value is not None else None

    def delete(self, key):
        return self.execute("DEL", key)

    def push(self, key, value):
        return self.execute("LPUSH", key, json.dumps(value, separators=(",", ":")))

    def pop_oldest(self, key):
        value = self.execute("RPOP", key)
        if value is None:
            return None
        return json.loads(value)

    def get_and_delete(self, key):
        """Atomically consume a one-time value when Redis supports GETDEL."""
        value = self.execute("GETDEL", key)
        return json.loads(value) if value is not None else None

    def record_hit(self, workspace_id, org, event):
        """Update hot rates and enqueue one coalesced Sprite pipeline job."""
        bucket = int(float(event["at"]) // 60)
        scope = f"{workspace_id}:{org}:{event['app']}"
        app_key = f"bugle:hot:hits:{scope}:{bucket}"
        machine_key = f"{app_key}:machine:{event.get('machine') or 'unknown'}"
        app_users_key = f"{app_key}:users"
        machine_users_key = f"{machine_key}:users"
        latest_key = f"bugle:hot:latest-hits:{scope}"
        cooldown_key = f"bugle:sprite:pipeline-cooldown:{scope}"
        queue_key = "bugle:sprite:jobs"
        traffic_type = event.get("traffic_type") or (
            "browser" if str(event.get("path", "")).startswith("/socket.io") else "user"
        )
        fingerprint_scope = event.get("fingerprint_scope", "request")
        fingerprint = event.get("user_fingerprint") or ""
        job = {
            "type": "run_pipeline",
            "workspace_id": workspace_id,
            "org": org,
            "app": event["app"],
            "reason": "new_hit",
            "requested_at": event["at"],
        }
        script = """
        for i = 1, 2 do
          redis.call('HINCRBY', KEYS[i], 'total', 1)
          redis.call('HINCRBY', KEYS[i], ARGV[1], 1)
          redis.call('EXPIRE', KEYS[i], 120)
        end
        if ARGV[2] == 'user' and ARGV[3] ~= '' then
          redis.call('SADD', KEYS[3], ARGV[3])
          redis.call('SADD', KEYS[4], ARGV[3])
          redis.call('EXPIRE', KEYS[3], 120)
          redis.call('EXPIRE', KEYS[4], 120)
        end
        redis.call('LPUSH', KEYS[5], ARGV[4])
        redis.call('LTRIM', KEYS[5], 0, 49)
        redis.call('EXPIRE', KEYS[5], 86400)
        if redis.call('SET', KEYS[6], '1', 'EX', 10, 'NX') then
          redis.call('LPUSH', KEYS[7], ARGV[5])
          redis.call('LTRIM', KEYS[7], 0, 999)
          return 1
        end
        return 0
        """
        return self.execute(
            "EVAL", script, 7,
            app_key, machine_key, app_users_key, machine_users_key,
            latest_key, cooldown_key, queue_key,
            "browser" if traffic_type == "browser" else "organic",
            fingerprint_scope,
            fingerprint,
            json.dumps(event, separators=(",", ":")),
            json.dumps(job, separators=(",", ":")),
        )

    def enqueue_pipeline(self, workspace_id, org, app, reason):
        """Queue a coalesced run_pipeline job for the Sprite worker."""
        scope = f"{workspace_id}:{org}:{app}"
        job = {
            "type": "run_pipeline",
            "workspace_id": workspace_id,
            "org": org,
            "app": app,
            "reason": reason,
        }
        script = """
        if redis.call('SET', KEYS[1], '1', 'EX', 10, 'NX') then
          redis.call('LPUSH', KEYS[2], ARGV[1])
          redis.call('LTRIM', KEYS[2], 0, 999)
          return 1
        end
        return 0
        """
        return self.execute(
            "EVAL",
            script,
            2,
            f"bugle:sprite:pipeline-cooldown:{scope}",
            "bugle:sprite:jobs",
            json.dumps(job, separators=(",", ":")),
        )

    def enqueue_telegram_message(self, update_id, job):
        """Queue a Telegram chat message once, even if Telegram retries its webhook."""
        script = """
        if redis.call('SET', KEYS[1], '1', 'EX', 604800, 'NX') then
          redis.call('LPUSH', KEYS[2], ARGV[1])
          redis.call('LTRIM', KEYS[2], 0, 999)
          return 1
        end
        return 0
        """
        return self.execute(
            "EVAL",
            script,
            2,
            f"bugle:telegram:update:{update_id}",
            "bugle:sprite:jobs",
            json.dumps(job, ensure_ascii=False, separators=(",", ":")),
        )

    def cache_logs(self, workspace_id, org, app, logs):
        """Keep a bounded, short-lived set of recent redacted logs in Redis."""
        if not logs:
            return None
        key = f"bugle:hot:latest-logs:{workspace_id}:{org}:{app}"
        values = [
            json.dumps(item, ensure_ascii=False, separators=(",", ":"))
            for item in logs[-50:]
        ]
        script = """
        for i = 1, #ARGV do redis.call('LPUSH', KEYS[1], ARGV[i]) end
        redis.call('LTRIM', KEYS[1], 0, 49)
        redis.call('EXPIRE', KEYS[1], 43200)
        return #ARGV
        """
        return self.execute("EVAL", script, 1, key, *values)

    def cache_summary(self, workspace_id, org, app, summary):
        """Cache the latest JSON summary briefly; SQL remains authoritative."""
        key = f"bugle:hot:summary:{workspace_id}:{org}:{app}"
        return self.set(key, summary, ttl=3600)

    def release_lock(self, key, value):
        script = (
            "if redis.call('get', KEYS[1]) == ARGV[1] then "
            "return redis.call('del', KEYS[1]) else return 0 end"
        )
        return self.execute("EVAL", script, 1, key, json.dumps(value, separators=(",", ":")))

redis = RedisRest()
