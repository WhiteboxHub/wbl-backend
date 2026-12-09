"""Isolated browser bridge and provider-routing regression tests; no live DB."""
import asyncio
import json
from unittest.mock import AsyncMock, MagicMock
import pytest
from fapi.ai_prep.clients import ollama_browser_bridge as bridge
from fapi.ai_prep.core.llm_evaluation.local_intro import intro_schema, intro_shape, compact_intro_prompt
from fapi.ai_prep.orchestrator import llm_orchestrator as orch
from fapi.ai_prep.core.llm_evaluation.engine import EvalEngine

@pytest.fixture(autouse=True)
def isolated_bridge(monkeypatch):
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("ENABLE_BROWSER_OLLAMA", "true")
    monkeypatch.setattr(bridge, "_state", lambda: bridge._lock)
    bridge._configs.clear()
    bridge._jobs.clear()
    yield
    bridge._configs.clear()
    bridge._jobs.clear()

def job(cid=1):
    return bridge.enqueue(cid, "test-model", "system", "user", 128)

def test_registration_heartbeat_removal():
    bridge.register(1, "test-model")
    assert bridge.configured_model(1) == "test-model"
    assert bridge.ready(1, "test-model")
    assert not bridge.ready(2, "test-model")
    assert not bridge.ready(1, "different")
    assert bridge.heartbeat(1) == "test-model"
    bridge.clear_configuration(1)
    assert bridge.configured_model(1) is None

def test_candidate_isolation_and_replay():
    jid = job()
    assert bridge.claim(2) is None
    claimed = bridge.claim(1)
    assert claimed["id"] == jid
    assert bridge.claim(1) is None
    assert not bridge.submit(2, jid, claimed["lease"], "{}")
    assert not bridge.submit(1, jid, "wrong", "{}")
    assert bridge.submit(1, jid, claimed["lease"], "{}")
    assert not bridge.submit(1, jid, claimed["lease"], "{}")
    assert bridge._read_result(1, jid)["result"] == "{}"

def test_expiry():
    jid = job()
    bridge._jobs[(1,jid)]["expires"] = 0
    assert bridge.claim(1) is None
    bridge.register(1,"test-model")
    bridge._configs[1]["presence"] = 0
    assert not bridge.ready(1,"test-model")

def test_queue_limits_and_payload():
    for _ in range(4):
        job()
    with pytest.raises(RuntimeError, match="full"):
        job()
    with pytest.raises(ValueError):
        bridge.enqueue(2, "test-model", "x"*(bridge.MAX_BYTES+1), "", 1)

def test_disabled_environment(monkeypatch):
    monkeypatch.setenv("APP_ENV","production")
    assert not bridge.enabled()
    with pytest.raises(RuntimeError):
        job()

def test_infer_roundtrip_and_schema():
    async def exercise():
        schema={"type":"object"}
        task=asyncio.create_task(bridge.infer(1,"test-model","system","user",128,2,json_schema=schema))
        await asyncio.sleep(.01)
        claimed=bridge.claim(1)
        assert claimed["json_schema"] == schema
        assert bridge.submit(1,claimed["id"],claimed["lease"],'{"ok":true}')
        assert json.loads(await task) == {"ok":True}
        assert not bridge._jobs
    asyncio.run(exercise())

def test_infer_failure_cleanup():
    async def exercise():
        task=asyncio.create_task(bridge.infer(1,"test-model","system","user",128,2))
        await asyncio.sleep(.01)
        claimed=bridge.claim(1)
        bridge.submit(1,claimed["id"],claimed["lease"],"inference error",True)
        with pytest.raises(RuntimeError,match="inference error"):
            await task
        assert not bridge._jobs
    asyncio.run(exercise())

def test_timeout_cleanup():
    with pytest.raises(TimeoutError):
        asyncio.run(bridge.infer(1,"test-model","system","user",128,.01))
    assert not bridge._jobs

def test_schema_valid():
    from jsonschema import Draft7Validator
    Draft7Validator.check_schema(intro_schema())
    assert "intro_evaluation" in intro_shape()
    assert len(compact_intro_prompt()) < 12000

@pytest.mark.parametrize("provider", ["openai","Gemini","Claude"])
def test_cloud_intro_prompt_preserved(monkeypatch,provider):
    invoke=AsyncMock(return_value="{}")
    monkeypatch.setattr(orch,"_invoke_llm",invoke)
    monkeypatch.setattr(orch,"_assemble_evaluation_results",MagicMock(return_value={}))
    infer=AsyncMock(side_effect=AssertionError("Cloud must not use browser bridge"))
    monkeypatch.setattr(bridge,"infer",infer)
    args=dict(candidate_id=1,assessment_type="INTRO",transcript_text="Synthetic answer.",audio_telemetry={},video_telemetry={},llm_config={"provider":provider,"api_key":"synthetic-test-key","model":"test"})
    asyncio.run(orch.run_evaluation(**args))
    assert invoke.await_count >= 1
    call=invoke.await_args_list[0].kwargs
    assert call["system_prompt"] == EvalEngine().build_prompt(assessment_type="INTRO",transcript_text="Synthetic answer.",resume_json=None,qa_context=None,jd_text=None)["system_prompt"]
    assert call["max_tokens"] == 8192
    assert not infer.called

def test_local_intro_uses_compact_prompt(monkeypatch):
    from jsonschema import validate
    def sample(s):
        if "enum" in s: return s["enum"][0]
        if s["type"]=="object": return {k:sample(v) for k,v in s["properties"].items()}
        if s["type"]=="array": return []
        if s["type"]=="integer": return 1
        return "Synthetic"
    payload=sample(intro_schema())
    validate(payload,intro_schema())
    infer=AsyncMock(return_value=json.dumps(payload))
    monkeypatch.setattr(bridge,"infer",infer)
    monkeypatch.setattr(orch,"_validate_response",MagicMock(return_value=payload))
    monkeypatch.setattr(orch,"_assemble_evaluation_results",MagicMock(return_value={"transcript_evaluation":payload}))
    invoke=AsyncMock(side_effect=AssertionError("Local must not call cloud"))
    monkeypatch.setattr(orch,"_invoke_llm",invoke)
    result=asyncio.run(orch.run_evaluation(candidate_id=1,assessment_type="INTRO",transcript_text="Synthetic answer.",audio_telemetry={},video_telemetry={},llm_config={"provider":"OllamaBrowser","model":"test-model"}))
    args=infer.await_args_list[0].args
    assert args[2]==compact_intro_prompt()
    assert args[4]==4096
    assert infer.await_args_list[0].kwargs["json_schema"]==intro_schema()
    assert result["transcript_evaluation"]["evaluation_source"]=="browser_ollama_unverified"
    assert not invoke.called


def test_explicit_opt_in(monkeypatch):
    monkeypatch.delenv("ENABLE_BROWSER_OLLAMA", raising=False)
    assert not bridge.enabled()

def test_expired_lease_reclaimed_and_old_result_rejected():
    jid = job()
    first = bridge.claim(1)
    bridge._jobs[(1, jid)]["lease_expires"] = 0
    second = bridge.claim(1)
    assert second["id"] == jid
    assert second["lease"] != first["lease"]
    assert not bridge.submit(1, jid, first["lease"], "{}")
    assert bridge.submit(1, jid, second["lease"], "{}")

def test_heartbeat_renews_only_matching_lease():
    bridge.register(1, "test-model")
    jid = job()
    claimed = bridge.claim(1)
    old = bridge._jobs[(1, jid)]["lease_expires"]
    bridge.heartbeat(1, jid, "wrong")
    assert bridge._jobs[(1, jid)]["lease_expires"] == old
    bridge.heartbeat(1, jid, claimed["lease"])
    assert bridge._jobs[(1, jid)]["lease_expires"] >= old

def test_removal_preserves_completed_result():
    jid = job()
    claimed = bridge.claim(1)
    assert bridge.submit(1, jid, claimed["lease"], "{}")
    bridge.clear_configuration(1)
    assert bridge._read_result(1, jid)["result"] == "{}"
