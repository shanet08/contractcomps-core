"""This college's copy of ContractComps: its AI provider, encrypted API key, monthly spending cap and usage log.

Kept in CC_DATA (default ./instance). The key is encrypted with CC_SECRET_KEY, which lives only in the
host's settings, never in this folder. The key is never returned to a page, written to the usage log or
shown in an error: redact() strips it from any text that leaves this module.
The usage log holds date, provider, model, tokens and estimated cost only: no contract, proposal or census text."""
import base64, csv, datetime, hashlib, json, os, re
from pathlib import Path

from .llm import PROVIDERS, cost, make_llm

FIELDS = ["when", "provider", "model", "purpose", "tokens_in", "tokens_out", "est_usd"]
DEFAULT_CAP = 25.0
KEYLIKE = re.compile(r"(sk-[\w-]{6,}|AIza[\w-]{10,}|sk-ant-[\w-]{6,})")


class CapReached(Exception):
    pass


def data_dir():
    d = Path(os.environ.get("CC_DATA") or Path(__file__).parent.parent / "instance")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _fernet():
    secret = os.environ.get("CC_SECRET_KEY", "")
    if not secret:
        return None
    from cryptography.fernet import Fernet
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))


def settings():
    p = data_dir() / "settings.json"
    return json.loads(p.read_text()) if p.exists() else {}


def save(provider, model, key="", cap=None):
    """Store the provider choice; a blank key keeps the stored one. Raises ValueError with a safe message."""
    if provider not in PROVIDERS:
        raise ValueError("Pick a provider from the list.")
    s = settings()
    if key:
        f = _fernet()
        if not f:
            raise ValueError("CC_SECRET_KEY is not set on this server, so a key can't be stored safely. Ask whoever hosts this copy to set it.")
        s["key_enc"], s["key_last4"] = f.encrypt(key.strip().encode()).decode(), key.strip()[-4:]
    elif s.get("provider") != provider:
        s.pop("key_enc", None), s.pop("key_last4", None)   # a key belongs to one provider
    s.update(provider=provider, model=model or PROVIDERS[provider][1], cap=float(cap if cap not in (None, "") else s.get("cap", DEFAULT_CAP)))
    (data_dir() / "settings.json").write_text(json.dumps(s))
    return s


def _key(s):
    f = _fernet()
    if not (s.get("key_enc") and f):
        return None
    from cryptography.fernet import InvalidToken
    try:
        return f.decrypt(s["key_enc"].encode()).decode()
    except InvalidToken:      # CC_SECRET_KEY changed: the admin must enter the key again
        return None


def redact(text, s=None):
    """Text safe to show or store: the stored key, and anything shaped like an API key, replaced."""
    text = str(text)
    k = _key(settings() if s is None else s)
    if k:
        text = text.replace(k, "[key hidden]")
    return KEYLIKE.sub("[key hidden]", text)


def usage_rows():
    p = data_dir() / "usage.csv"
    return list(csv.DictReader(open(p, encoding="utf-8"))) if p.exists() else []


def month_spend(now=None):
    m = (now or datetime.datetime.now()).strftime("%Y-%m")
    return sum(float(r["est_usd"]) for r in usage_rows() if r["when"].startswith(m))


def log(provider, model, purpose, tokens_in, tokens_out):
    p = data_dir() / "usage.csv"
    new = not p.exists()
    with open(p, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, FIELDS)
        if new:
            w.writeheader()
        w.writerow({"when": datetime.datetime.now().isoformat(timespec="seconds"), "provider": provider, "model": model,
                    "purpose": purpose, "tokens_in": tokens_in, "tokens_out": tokens_out,
                    "est_usd": f"{cost(model, tokens_in, tokens_out):.4f}"})


class Metered:
    """Wraps a model so every call checks the monthly cap first and is logged after."""

    def __init__(self, inner, provider, purpose, cap):
        self.inner, self.provider, self.purpose, self.cap = inner, provider, purpose, cap
        self.model = getattr(inner, "model", "?")

    def complete(self, system, user):
        if month_spend() >= self.cap:
            raise CapReached(f"This month's AI spending cap (${self.cap:,.2f}) is reached. An admin can raise it on the Admin screen.")
        try:
            return self.inner.complete(system, user)
        finally:
            self.last_stop = getattr(self.inner, "last_stop", None)
            log(self.provider, self.model, self.purpose, *getattr(self.inner, "last_usage", (0, 0)))


def get_llm(purpose, stub=None):
    """The model for one paid call: tests' stub, else this copy's saved provider and key, else the
    Anthropic key from the environment (how a single-user pilot runs). Always metered."""
    s = settings()
    cap = float(s.get("cap", DEFAULT_CAP))
    if stub is not None:
        return Metered(stub, "stub", purpose, cap)
    k = _key(s)
    if k:
        return Metered(make_llm(s["provider"], k, s.get("model")), s["provider"], purpose, cap)
    from .llm import AnthropicLLM
    return Metered(AnthropicLLM(), "anthropic", purpose, cap)
