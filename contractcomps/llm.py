"""Model interface. Every paid call goes through complete(system, user) -> text, so the provider is a
setting: Anthropic (Claude), OpenAI or Google (Gemini), each with that company's official library.
Tests use StubLLM. last_usage is (input tokens, output tokens) of the last call, for the usage log."""
import json
import os

PROVIDERS = {  # provider -> (label, default model, models offered on the admin screen)
    "anthropic": ("Anthropic (Claude)", "claude-sonnet-5-5", ["claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"]),
    "openai": ("OpenAI", "gpt-6.2-sol", ["gpt-6.2-sol", "gpt-6.3-astra", "gpt-6.1-terra", "gpt-6-luna"]),
    "google": ("Google (Gemini)", "gemini-3.8-flash", ["gemini-3.8-flash", "gemini-3.1-pro-preview"]),
}
# USD per million tokens (input, output), list prices checked Dec 12 2026; for the usage log's estimate only.
# shortcut: Gemini Flash rises to 1.50/7.50 on Jan 1 2027 and Pro doubles past 200k-token prompts; update here.
PRICES = {"claude-sonnet-5-5": (2, 10), "claude-opus-5-5": (4, 20), "claude-haiku-5-5": (0.10, 0.50),
          "gpt-6.2-sol": (2, 10), "gpt-6.3-astra": (8, 40), "gpt-6.1-terra": (1, 5), "gpt-6-luna": (0.10, 0.50),
          "gemini-3.8-flash": (0.75, 3.75), "gemini-3.1-pro-preview": (2, 12)}
MAX_TOKENS = 8000      # several employee groups' quotes can be long


def cost(model, tokens_in, tokens_out):
    """Estimated USD; unknown models are priced like the dearest listed one so caps stay safe."""
    pin, pout = PRICES.get(model, max(PRICES.values()))
    return (tokens_in * pin + tokens_out * pout) / 1e6


class StubLLM:
    model = "stub"
    last_usage = (0, 0)

    def __init__(self, responses):
        self.responses = list(responses)

    def complete(self, system, user):
        return self.responses.pop(0)


class AnthropicLLM:
    def __init__(self, model="claude-sonnet-5-5", max_tokens=MAX_TOKENS, api_key=None):
        import anthropic  # pip install anthropic
        self.client = anthropic.Anthropic(api_key=api_key or os.environ.get("CONTRACTCOMPS_API_KEY") or os.environ["ANTHROPIC_API_KEY"])
        self.model, self.max_tokens = model, max_tokens
        self.last_stop, self.last_usage = None, (0, 0)

    def complete(self, system, user):
        r = self.client.messages.create(model=self.model, max_tokens=self.max_tokens, system=system,
                                        messages=[{"role": "user", "content": user}])
        self.last_stop = getattr(r, "stop_reason", None)
        self.last_usage = (r.usage.input_tokens, r.usage.output_tokens)
        return "".join(b.text for b in r.content if getattr(b, "type", "") == "text")

    def batch(self, prompts, batch_id=None, poll=60, on_created=print):
        """Batch API (half price, results within 24 h, usually under 1 h).
        prompts: {custom_id: (system, user)}. Returns {custom_id: text}; a failed request is
        missing from the result, which the caller treats as an unreadable reply.
        last_usage becomes the whole batch's (input, output) tokens.
        Pass batch_id to collect a batch that was already sent (e.g. after a restart)."""
        import time
        if not batch_id:
            batch_id = self.client.messages.batches.create(requests=[
                {"custom_id": cid, "params": dict(model=self.model, max_tokens=self.max_tokens, system=s,
                                                  messages=[{"role": "user", "content": u}])}
                for cid, (s, u) in prompts.items()]).id
            on_created(batch_id)
        while self.client.messages.batches.retrieve(batch_id).processing_status != "ended":
            time.sleep(poll)
        out, tin, tout = {}, 0, 0
        for r in self.client.messages.batches.results(batch_id):
            if r.result.type == "succeeded":
                m = r.result.message
                tin, tout = tin + m.usage.input_tokens, tout + m.usage.output_tokens
                out[r.custom_id] = "".join(b.text for b in m.content if getattr(b, "type", "") == "text")
        self.last_usage = (tin, tout)
        return out


class OpenAILLM:
    def __init__(self, model="gpt-6.2-sol", max_tokens=MAX_TOKENS, api_key=None):
        import openai  # pip install openai
        self.client = openai.OpenAI(api_key=api_key)
        self.model, self.max_tokens = model, max_tokens
        self.last_stop, self.last_usage = None, (0, 0)

    def complete(self, system, user):
        r = self.client.responses.create(model=self.model, instructions=system, input=user,
                                         max_output_tokens=self.max_tokens)
        self.last_stop = "max_tokens" if getattr(r, "status", "") == "incomplete" else None
        self.last_usage = (r.usage.input_tokens, r.usage.output_tokens)
        return r.output_text


class GoogleLLM:
    def __init__(self, model="gemini-3.8-flash", max_tokens=MAX_TOKENS, api_key=None):
        from google import genai  # pip install google-genai
        self.client, self.types = genai.Client(api_key=api_key), genai.types
        self.model, self.max_tokens = model, max_tokens
        self.last_stop, self.last_usage = None, (0, 0)

    def complete(self, system, user):
        r = self.client.models.generate_content(
            model=self.model, contents=user,
            config=self.types.GenerateContentConfig(system_instruction=system, max_output_tokens=self.max_tokens))
        u = r.usage_metadata
        self.last_usage = ((u.prompt_token_count or 0), (u.candidates_token_count or 0)) if u else (0, 0)
        return r.text or ""


CLASSES = {"anthropic": AnthropicLLM, "openai": OpenAILLM, "google": GoogleLLM}


def make_llm(provider, api_key, model=None):
    if provider not in CLASSES:
        raise ValueError(f"Unknown provider: {provider}")
    return CLASSES[provider](model=model or PROVIDERS[provider][1], api_key=api_key)


def parse_json(text):
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        return None
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
