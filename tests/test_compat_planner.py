"""OpenAI-compatible planner (used for free-tier providers), tested against a fake HTTP endpoint."""
import json

from amber.agent.compat import (OpenAICompatPlanner, clean_schema, from_openai_message, to_openai_messages,
                                to_openai_tools)
from tests.helpers import fresh_agent


class FakeEndpoint:
    def __init__(self, replies):
        self.replies, self.requests = list(replies), []

    def __call__(self, url, headers, payload):
        self.requests.append((url, headers, payload))
        status, body, hdrs = self.replies.pop(0)
        return status, body, hdrs


def ok_reply(message, pt=100, ct=20):
    return 200, {"choices": [{"message": message}], "usage": {"prompt_tokens": pt, "completion_tokens": ct}}, {}


def call(id_, name, **args):
    return {"id": id_, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def test_schema_cleaning_drops_unsupported_keywords():
    s = {"type": "object", "additionalProperties": False,
         "properties": {"d": {"type": "string", "pattern": "^x$"}, "n": {"type": "array", "items": {"type": "object", "additionalProperties": False}}}}
    c = clean_schema(s)
    assert "additionalProperties" not in json.dumps(c) and "pattern" not in json.dumps(c)
    t = to_openai_tools([{"name": "f", "description": "d", "input_schema": s}])[0]
    assert t["type"] == "function" and t["function"]["name"] == "f"


def test_message_translation_both_directions():
    msgs = [{"role": "user", "content": "JOB: x"},
            {"role": "assistant", "content": [{"type": "text", "text": "looking"},
                                              {"type": "tool_use", "id": "c1", "name": "list_submittals", "input": {}, "extra_content": {"google": {"thought_signature": "sig"}}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c1", "content": "{\"ok\": true}"}]}]
    out = to_openai_messages("SYS", msgs)
    assert [m["role"] for m in out] == ["system", "user", "assistant", "tool"]
    assert out[2]["tool_calls"][0]["extra_content"] == {"google": {"thought_signature": "sig"}}   # echoed back
    assert out[3] == {"role": "tool", "tool_call_id": "c1", "content": "{\"ok\": true}"}


def test_response_parsing_handles_missing_duplicate_ids_and_bad_json():
    blocks = from_openai_message({"content": None, "tool_calls": [
        {"id": "", "type": "function", "function": {"name": "a", "arguments": "{}"}},
        {"id": "same", "type": "function", "function": {"name": "b", "arguments": "{\"x\": 1}"}},
        {"id": "same", "type": "function", "function": {"name": "c", "arguments": "not json"}}]})
    ids = [b["id"] for b in blocks]
    assert len(set(ids)) == 3 and all(ids)
    assert blocks[1]["input"] == {"x": 1} and "_unparsed_arguments" in blocks[2]["input"]


def test_retries_rate_limits_then_succeeds():
    ep = FakeEndpoint([(429, {"error": "slow down"}, {"Retry-After": "7"}), (503, {}, {}),
                       ok_reply({"content": "hi", "tool_calls": [call("t1", "wait_for_events", reason="x")]})])
    sleeps = []
    p = OpenAICompatPlanner("m", "https://example.test/v1/", "KEY", post=ep, sleep=sleeps.append, min_interval_s=0)
    turn = p.next_turn({}, [{"role": "user", "content": "go"}], [{"name": "f", "description": "d", "input_schema": {"type": "object"}}])
    assert sleeps[0] == 7.0 and len(sleeps) == 2 and len(ep.requests) == 3
    assert ep.requests[0][0] == "https://example.test/v1/chat/completions"
    assert ep.requests[0][1]["Authorization"] == "Bearer KEY"
    assert turn.usage["input_tokens"] == 100 and turn.content[-1]["name"] == "wait_for_events"


def test_hard_error_is_raised_with_status():
    p = OpenAICompatPlanner("m", "https://example.test", "K", post=FakeEndpoint([(401, {"error": "bad key"}, {})]), sleep=lambda s: None)
    try:
        p.next_turn({}, [{"role": "user", "content": "x"}], [])
        assert False
    except RuntimeError as e:
        assert "401" in str(e)


def test_full_job_with_compat_planner(tmp_path):
    report = {"summary": "ok", "needs_human": [], "items": [{"id": "S-001", "finding": "late", "confidence": 0.9,
                                                              "sources": ["world:submittals/S-001"]}]}
    ep = FakeEndpoint([ok_reply({"content": "checking", "tool_calls": [call("a", "list_submittals", overdue_only=True)]}),
                       ok_reply({"content": None, "tool_calls": [call("b", "submit_report", report=report)]})])
    a = fresh_agent(tmp_path, OpenAICompatPlanner("m", "https://x.test", "K", post=ep, sleep=lambda s: None, min_interval_s=0))
    job = a.submit("Which submittals are late?")
    j = a.ledger.get_job(job)
    assert j["status"] == "COMPLETED" and j["report"]["items"][0]["id"] == "S-001"
    second = ep.requests[1][2]["messages"]
    assert second[-1]["role"] == "tool" and second[-1]["tool_call_id"] == "a"
    assert a.ledger.llm_usage(job)["calls"] == 2


def test_gemini_key_alone_configures_the_compat_planner(tmp_path, monkeypatch):
    from amber.agent.planner import make_planner
    import os

    from amber.config import GEMINI_BASE_URL, load_dotenv, load_settings

    monkeypatch.setattr(os, "environ", dict(os.environ))   # load_dotenv writes os.environ; keep it local
    for k in ("ANTHROPIC_API_KEY", "AMBER_API_KEY", "AMBER_BASE_URL", "AMBER_MODEL", "AMBER_PLANNER",
              "GEMINI_API_KEY", "GOOGLE_API_KEY", "AMBER_MIN_INTERVAL_S"):
        monkeypatch.delenv(k, raising=False)
    env = tmp_path / ".env"
    env.write_text('# comment\nGEMINI_API_KEY="abc123"\n', encoding="utf-8")
    load_dotenv(env)
    assert os.environ["AMBER_API_KEY"] == "abc123" and os.environ["AMBER_BASE_URL"] == GEMINI_BASE_URL
    assert make_planner(load_settings(tmp_path)).name == "compat"
    monkeypatch.setenv("AMBER_PLANNER", "offline")
    assert make_planner(load_settings(tmp_path)).name == "offline"
