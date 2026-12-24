"""Browser-hosted local inference exchange with transactional MySQL state."""
import asyncio
import json
import logging
import os
import secrets
import threading
from contextlib import contextmanager
import time

logger = logging.getLogger(__name__)
MAX_BYTES = 2 * 1024 * 1024
TTL = 900
LEASE_TTL = 60
_lock = threading.RLock()
_configs = {}
_jobs = {}

# Tests explicitly substitute the in-memory lock; application state is shared via MySQL.
@contextmanager
def _mysql_state():
    from sqlalchemy import text
    from fapi.db.database import engine
    with _lock, engine.begin() as conn:
        row = conn.execute(text("SELECT payload FROM browser_ollama_state WHERE id = 1 FOR UPDATE")).scalar_one()
        state = json.loads(row) if isinstance(row, str) else row
        _configs.clear()
        _configs.update({int(k): v for k, v in state["configs"].items()})
        _jobs.clear()
        _jobs.update({(int(k.split(":", 1)[0]), k.split(":", 1)[1]): v for k, v in state["jobs"].items()})
        try:
            yield
            payload = json.dumps({"configs": _configs, "jobs": {f"{k[0]}:{k[1]}": v for k, v in _jobs.items()}})
            conn.execute(text("UPDATE browser_ollama_state SET payload = :payload WHERE id = 1"), {"payload": payload})
        finally:
            _configs.clear()
            _jobs.clear()

_state = _mysql_state


def enabled():
    app_env = os.getenv("APP_ENV", "").strip().lower()
    feature_enabled = (
        os.getenv("ENABLE_BROWSER_OLLAMA", "").strip().lower()
        in ("1", "true")
    )
    allowed_environments = {
        "local",
        "development",
        "dev",
        "production",
        "prod",
    }
    return app_env in allowed_environments and feature_enabled


def _require_enabled():
    if not enabled():
        raise RuntimeError("Browser Ollama inference is disabled. Check APP_ENV and ENABLE_BROWSER_OLLAMA.")


def _prune():
    now = time.time()
    for key, value in list(_configs.items()):
        if value.get("expires", float("inf")) <= now:
            del _configs[key]
    for key, value in list(_jobs.items()):
        if value["expires"] <= now:
            del _jobs[key]


def register(candidate_id, model):
    _require_enabled()
    if not isinstance(model, str) or not model or len(model) > 128:
        raise ValueError("Invalid model.")
    with _state():
        _prune()
        now = time.time()
        _configs[int(candidate_id)] = {"model": model, "presence": now + 45}


def configured_model(candidate_id):
    if not enabled():
        return None
    with _state():
        _prune()
        return _configs.get(int(candidate_id), {}).get("model")


def heartbeat(candidate_id, job_id=None, lease=None):
    _require_enabled()
    with _state():
        _prune()
        cfg = _configs.get(int(candidate_id))
        if cfg:
            cfg["presence"] = time.time() + 45
            if job_id and lease:
                entry = _jobs.get(_job_key(candidate_id, job_id))
                if entry and entry["lease"] == lease and entry["result"] is None and entry.get("lease_expires", 0) > time.time():
                    entry["lease_expires"] = time.time() + LEASE_TTL
            return cfg["model"]
        return None


def ready(candidate_id, model):
    if not enabled():
        return False
    with _state():
        _prune()
        cfg = _configs.get(int(candidate_id))
        return bool(cfg and cfg["model"] == model and cfg["presence"] > time.time())


def clear_configuration(candidate_id):
    _require_enabled()
    with _state():
        _configs.pop(int(candidate_id), None)
        for key in list(_jobs):
            if key[0] == int(candidate_id) and _jobs[key]["result"] is None:
                _jobs[key]["result"] = {"error": True, "result": "Local configuration removed."}


def _job_key(candidate_id, job_id):
    if not isinstance(job_id, str) or len(job_id) != 32 or any(c not in "0123456789abcdef" for c in job_id):
        raise ValueError("Invalid inference job identifier.")
    return int(candidate_id), job_id


def enqueue(candidate_id, model, system_prompt, user_prompt, max_tokens, json_schema=None):
    _require_enabled()
    if not isinstance(model, str) or not model or len(model) > 128:
        raise ValueError("Invalid model.")
    job_id = secrets.token_hex(16)
    job = {"id": job_id, "model": model, "system_prompt": system_prompt,
           "user_prompt": user_prompt, "max_tokens": min(16384, max(1, int(max_tokens)))}
    if json_schema is not None:
        job["json_schema"] = json_schema
    if len(json.dumps(job).encode()) > MAX_BYTES:
        raise ValueError("Inference prompt exceeds limit.")
    with _state():
        _prune()
        if len(_jobs) >= 128 or sum(k[0] == int(candidate_id) for k in _jobs) >= 4:
            raise RuntimeError("Local inference queue is full.")
        _jobs[_job_key(candidate_id, job_id)] = {"job": job, "expires": time.time() + TTL,
                                                "lease": None, "result": None}
    return job_id


def claim(candidate_id):
    _require_enabled()
    with _state():
        _prune()
        for key, entry in _jobs.items():
            if key[0] == int(candidate_id) and entry["result"] is None and (entry["lease"] is None or entry.get("lease_expires", 0) <= time.time()):
                entry["lease"] = secrets.token_hex(16)
                entry["lease_expires"] = time.time() + LEASE_TTL
                return dict(entry["job"], lease=entry["lease"])
    return None


def submit(candidate_id, job_id, lease, result, error=False):
    _require_enabled()
    if not isinstance(result, str) or not result.strip() or len(result.encode()) > MAX_BYTES:
        raise ValueError("Invalid inference response.")
    with _state():
        _prune()
        entry = _jobs.get(_job_key(candidate_id, job_id))
        if not entry or not entry["lease"] or entry["lease"] != lease or entry.get("lease_expires", 0) <= time.time() or entry["result"] is not None:
            return False
        entry["result"] = {"error": bool(error), "result": result}
        entry["job"] = None
        return True


def _read_result(candidate_id, job_id):
    with _state():
        _prune()
        entry = _jobs.get(_job_key(candidate_id, job_id))
        return entry["result"] if entry else None


def _cleanup(candidate_id, job_id):
    with _state():
        _jobs.pop(_job_key(candidate_id, job_id), None)


async def validate_browser_ollama(candidate_id, model):
    challenge = secrets.token_hex(8)
    raw = await infer(candidate_id, model,
                      "Return a JSON object with a nonce field containing exactly the supplied string.",
                      challenge, 128, 45)
    parsed = json.loads(raw)
    if not isinstance(parsed, dict) or parsed.get("nonce") != challenge:
        raise ValueError("Local model did not return the requested challenge.")


async def infer(candidate_id, model, system_prompt, user_prompt, max_tokens, timeout_seconds, json_schema=None):
    job_id = await asyncio.to_thread(enqueue, candidate_id, model, system_prompt, user_prompt, max_tokens, json_schema)
    start = time.time()
    try:
        while time.time() - start < min(float(timeout_seconds), TTL - 5):
            data = await asyncio.to_thread(_read_result, candidate_id, job_id)
            if data:
                if data["error"]:
                    raise RuntimeError("Browser Ollama inference failed: " + str(data["result"])[:500])
                return data["result"]
            await asyncio.sleep(0.25)
        raise TimeoutError("Browser Ollama inference timed out. Keep the assessment tab open.")
    finally:
        await asyncio.to_thread(_cleanup, candidate_id, job_id)
