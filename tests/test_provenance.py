"""Guardrail: the core holds public-source material only. Fails if any tracked text file carries a marker of a
private employer or union source (cost workbooks, trackers, internal drives, rosters). Lane's published contracts,
schedules and rate sheets are public and allowed. To add a public file that trips a marker, add it to ALLOW with why."""
import re, subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MARKERS = [r"800,000 per", r"\b98064\b", r"104,?000,?000", r"Bargaining Costs", r"\bCDR\b", r"Voluntary Separation",
           r"Interpretation Register", r"\bBanner\b", r"LCC Drive", r"LCC[- ]layer", r"College exposure",
           r"Summary Costs", r"\b(from|import) lcc\b", r"phase2_engine", r"Shane's figures"]
# Google Drive links are allowed only when the owner publishes them on a public page (recorded here).
DRIVE_OK = {"17_sRoJLIXBoEuctn5M1jYf6V2SNpAlK9": "Lane Part-Time Faculty Benefits Summary (published benefits document; Lane benefit pages confirmed public Dec 12 2026)"}
ALLOW = {"tests/test_provenance.py": "lists the markers"}
TEXT = {".py", ".md", ".csv", ".json", ".txt", ".toml", ".cfg", ".ini", ".yml", ".yaml", ".html"}


def tracked():
    """Files git tracks (a college's local data, settings and outputs are never in the repository); every file
    when this copy is not a git checkout."""
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
        return [ROOT / x for x in out.decode().split("\0") if x]
    except (OSError, subprocess.CalledProcessError):
        return list(ROOT.rglob("*"))


def files():
    for p in tracked():
        rel = p.relative_to(ROOT).as_posix()
        if p.is_file() and p.suffix.lower() in TEXT and not rel.startswith((".git/", ".pytest_cache/")) \
                and "__pycache__" not in rel and rel not in ALLOW:
            yield rel, p.read_text(encoding="utf-8", errors="replace")


def test_no_private_source_markers():
    bad = [f"{rel}: {m}" for rel, text in files() for m in MARKERS if re.search(m, text, re.I)]
    assert not bad, "Private-source markers found:\n" + "\n".join(bad)


def test_drive_links_are_public_ones():
    bad = [f"{rel}: {i}" for rel, text in files() for i in re.findall(r"drive\.google\.com/[^\s\"',]*?/d/([\w-]+)", text)
           if i not in DRIVE_OK]
    assert not bad, "Unrecorded Google Drive links:\n" + "\n".join(bad)


def test_every_file_has_a_provenance_entry():
    prov = (ROOT / "PROVENANCE.md").read_text(encoding="utf-8")
    listed = {x for cell in re.findall(r"^\| ([^|]*`[^|]*) \|", prov, re.M) for x in re.findall(r"`([^`]+)`", cell)}
    tracked = {rel for rel, _ in files()} | {"PROVENANCE.md"} | set(ALLOW)
    missing = sorted(t for t in tracked if not any(t == l or (l.endswith("/") and t.startswith(l)) for l in listed))
    assert not missing, "Add these to PROVENANCE.md:\n" + "\n".join(missing)
