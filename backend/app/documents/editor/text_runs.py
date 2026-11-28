"""Formatting-preserving text replacement across runs.

Word and PowerPoint split text into "runs" (pieces with the same formatting), and
one visible word can span several runs. A naive `paragraph.text = ...` throws all
run formatting away. Here a match is replaced inside the first run it touches
(so it keeps that run's font, size, color, bold, ...) and the matched characters
are removed from the following runs, which keep their own formatting.
"""
from __future__ import annotations

import re
from typing import Callable, List, Sequence


def replace_in_runs(runs: Sequence, find: str, replace: str, match_case: bool = True,
                    text_of: Callable = lambda r: r.text, set_text: Callable = None) -> int:
    """Replace every occurrence of `find` in the concatenated run texts. Returns count."""
    if not find:
        return 0
    if set_text is None:
        def set_text(run, value):
            run.text = value
    texts: List[str] = [text_of(r) or "" for r in runs]
    full = "".join(texts)
    flags = 0 if match_case else re.IGNORECASE
    matches = list(re.finditer(re.escape(find), full, flags))
    if not matches:
        return 0

    # run boundaries in the concatenated string
    starts = []
    pos = 0
    for t in texts:
        starts.append(pos)
        pos += len(t)

    new_texts = list(texts)
    # walk matches from the end so earlier offsets stay valid
    for m in reversed(matches):
        m_start, m_end = m.start(), m.end()
        first_run = None
        for i, t in enumerate(texts):
            r_start, r_end = starts[i], starts[i] + len(t)
            if r_end <= m_start or r_start >= m_end or not t:
                continue
            local_start = max(m_start, r_start) - r_start
            local_end = min(m_end, r_end) - r_start
            current = new_texts[i]
            if first_run is None:
                first_run = i
                new_texts[i] = current[:local_start] + replace + current[local_end:]
            else:
                new_texts[i] = current[:local_start] + current[local_end:]
    for i, (old, new) in enumerate(zip(texts, new_texts)):
        if old != new:
            set_text(runs[i], new)
    return len(matches)
