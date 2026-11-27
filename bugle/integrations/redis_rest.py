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

    def get(self, key):
        value = self.execute("GET", key)
        if value is None:
            return None
        if isinstance(value, bytes):
            value = value.decode("utf-8")
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return value

    def set(self, key, value, ttl=None, only_if_absent=False):
        command = ["SET", key, json.dumps(value, separators=(",", ":"))]
        if ttl is not None:
            command.extend(["EX", int(ttl)])
        if only_if_absent:
            command.append("NX")
        return self.execute(*command)

    def delete(self, key):
        return self.execute("DEL", key)

    def increment(self, key, ttl):
        value = self.execute("INCR", key)
        self.execute("EXPIRE", key, int(ttl))
        return int(value)

    def push(self, key, value):
        return self.execute("LPUSH", key, json.dumps(value, separators=(",", ":")))

    def pop_oldest(self, key):
        value = self.execute("RPOP", key)
        if value is None:
            return None
        return json.loads(value)

    def release_lock(self, key, value):
        script = (
            "if redis.call('get', KEYS[1]) == ARGV[1] then "
            "return redis.call('del', KEYS[1]) else return 0 end"
        )
        return self.execute("EVAL", script, 1, key, value)

    def set_job(self, job_id, data, ttl=3600):
        return self.set(f"bugle:job:{job_id}", data, ttl=ttl)

    def get_job(self, job_id):
        return self.get(f"bugle:job:{job_id}")


redis = RedisRest()
