"""Named sign-ins for one college copy, kept in CC_DATA/users.json. Passwords are stored only as salted
scrypt hashes. Roles: 'reviewer' (may confirm or reject records; the name goes on the decision) and
'viewer' (read only). While no user exists, the shared CC_PASSWORD sign-in still works."""
import hashlib
import hmac
import json
import os
import re

from .instance import data_dir

ROLES = ("reviewer", "viewer")


def _path():
    return data_dir() / "users.json"


def load():
    p = _path()
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def _save(users):
    p = _path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(users, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def _hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1).hex()


def set_user(name, password, role):
    """Add a user or reset their password and role."""
    name = (name or "").strip()
    if not re.fullmatch(r"[\w .'-]{2,60}", name):
        raise ValueError("A user name is 2-60 letters, digits, spaces, dots, apostrophes or dashes.")
    if name.lower() == "claude":   # reviews.py reads reviewer "Claude" as Claude's own call, not a person's
        raise ValueError("That name is reserved.")
    if role not in ROLES:
        raise ValueError("Unknown role.")
    if len(password or "") < 10:
        raise ValueError("A password needs at least 10 characters.")
    salt = os.urandom(16).hex()
    users = load()
    users[name] = {"salt": salt, "hash": _hash(password, salt), "role": role}
    _save(users)


def remove(name):
    users = load()
    if users.pop(name, None) is not None:
        _save(users)


def check(name, password):
    """The user's role when the name and password match, else None."""
    u = load().get(name or "")
    if not u:
        _hash(password or "", "00" * 16)   # same work for an unknown name
        return None
    return u["role"] if hmac.compare_digest(_hash(password or "", u["salt"]), u["hash"]) else None
