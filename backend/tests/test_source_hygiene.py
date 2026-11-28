"""Guard against invisible control characters in source files (e.g. a regex \b that
became a literal backspace when code was generated through a shell heredoc)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_no_control_characters_in_python_sources():
    bad = []
    for path in list((ROOT / "app").rglob("*.py")) + list((ROOT / "scripts").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for n, line in enumerate(text.splitlines(), start=1):
            if any(ord(ch) < 32 and ch not in "\t" for ch in line):
                bad.append(f"{path.relative_to(ROOT)}:{n}")
    assert not bad, f"control characters found: {bad}"


def test_pdf_option_guards_match_real_requests():
    import re

    import app.agents.nodes as nodes

    src = Path(nodes.__file__).read_text(encoding="utf-8")
    assert r"\b(a[345]|letter|legal)\b" in src
    assert re.search(r"\b(a[345]|letter|legal)\b", "change the pdf pages a4 like that")
