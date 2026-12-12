"""Model interface. Production uses the Anthropic API; tests use a stub.
Keep all model calls behind complete() so providers and models can be swapped."""
import json
import os


class StubLLM:
    def __init__(self, responses):
        self.responses = list(responses)

    def complete(self, system, user):
        return self.responses.pop(0)


class AnthropicLLM:
    def __init__(self, model="claude-sonnet-5-5", max_tokens=8000):
        import anthropic  # pip install anthropic
        self.client = anthropic.Anthropic(api_key=os.environ.get("CONTRACTCOMPS_API_KEY") or os.environ["ANTHROPIC_API_KEY"])
        self.model = model
        self.max_tokens = max_tokens      # several employee groups' quotes can be long
        self.last_stop = None

    def complete(self, system, user):
        r = self.client.messages.create(model=self.model, max_tokens=self.max_tokens, system=system,
                                        messages=[{"role": "user", "content": user}])
        self.last_stop = getattr(r, "stop_reason", None)
        return "".join(b.text for b in r.content if getattr(b, "type", "") == "text")


def parse_json(text):
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        return None
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
