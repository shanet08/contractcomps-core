"""Each provider class turns (system, user) into that SDK's call and reads text + token counts back.
Fake clients stand in for the SDKs, so no network and no cost."""
from types import SimpleNamespace as NS
import pytest
from contractcomps import llm


def test_anthropic_call_shape():
    seen = {}
    m = llm.AnthropicLLM(api_key="k")
    m.client = NS(messages=NS(create=lambda **kw: seen.update(kw) or NS(
        stop_reason="end_turn", usage=NS(input_tokens=10, output_tokens=3),
        content=[NS(type="thinking", text="x"), NS(type="text", text="hi")])))
    assert m.complete("sys", "u") == "hi" and m.last_usage == (10, 3)
    assert seen["system"] == "sys" and seen["messages"] == [{"role": "user", "content": "u"}]


def test_openai_call_shape():
    seen = {}
    m = llm.OpenAILLM(api_key="k")
    m.client = NS(responses=NS(create=lambda **kw: seen.update(kw) or NS(
        status="completed", output_text="hi", usage=NS(input_tokens=7, output_tokens=2))))
    assert m.complete("sys", "u") == "hi" and m.last_usage == (7, 2)
    assert seen["instructions"] == "sys" and seen["input"] == "u" and seen["model"] == "gpt-6.2-sol"


def test_google_call_shape():
    seen = {}
    m = llm.GoogleLLM(api_key="k")
    m.client = NS(models=NS(generate_content=lambda **kw: seen.update(kw) or NS(
        text="hi", usage_metadata=NS(prompt_token_count=5, candidates_token_count=1))))
    assert m.complete("sys", "u") == "hi" and m.last_usage == (5, 1)
    assert seen["contents"] == "u" and seen["config"].system_instruction == "sys"


def test_make_llm_and_cost():
    assert isinstance(llm.make_llm("openai", "k"), llm.OpenAILLM)
    assert llm.make_llm("google", "k", "gemini-3.1-pro-preview").model == "gemini-3.1-pro-preview"
    with pytest.raises(ValueError):
        llm.make_llm("other", "k")
    assert llm.cost("claude-sonnet-5-5", 1_000_000, 100_000) == pytest.approx(3.0)
    assert llm.cost("unknown-model", 1_000_000, 0) == 8      # priced like the dearest model
