"""Saved peer groups: a named set of comparator colleges, picked once and reused on every screen and export.
Kept in CC_DATA/peer_groups.csv (name, college). College names only: public data."""
import csv

from .instance import data_dir


def _path():
    return data_dir() / "peer_groups.csv"


def load():
    """{group name: [colleges]} in file order."""
    out = {}
    if _path().exists():
        for r in csv.DictReader(open(_path(), encoding="utf-8")):
            out.setdefault(r["name"], []).append(r["college"])
    return out


def _write(groups):
    with open(_path(), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["name", "college"])
        w.writerows((n, c) for n, cs in groups.items() for c in cs)


def save(name, colleges, known):
    """Create or replace a group. Names and colleges are checked against the data, never trusted as given."""
    name = " ".join(str(name).split())[:60]
    colleges = sorted(set(colleges))
    if not name:
        raise ValueError("Give the group a name")
    if not colleges:
        raise ValueError("Pick at least one college")
    if any(c not in known for c in colleges):
        raise ValueError("Unknown college")
    groups = load()
    groups[name] = colleges
    _write(groups)


def delete(name):
    groups = load()
    groups.pop(name, None)
    _write(groups)
