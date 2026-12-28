"""Merge two edits to an idea's notes.

Everything else in an IDEA.md is a value or a list item, and an edit to one is
simply applied to the file as it stands (see ``app.ideas``). Notes are prose:
the page sends the whole text back, so if the repo's copy moved while somebody
was typing, one of the two would be lost. This keeps both.
"""

from __future__ import annotations

from difflib import SequenceMatcher


def _merge_lines(base: list[str], ours: list[str], theirs: list[str]) -> list[str]:
    """Line-level three-way merge, anchored on lines both sides left alone.

    Notes are prose, and prose is the one part of the file where two people
    editing different paragraphs is ordinary. Anchoring on the lines that
    survived in both versions lets each side's edits through. A region both
    rewrote keeps both versions, the repo's first — the duplication is visible
    and happens once, where a dropped paragraph is invisible and permanent.
    """
    if base == ours:
        return theirs
    if base == theirs:
        return ours

    def index_map(other: list[str]) -> dict[int, int]:
        mapping: dict[int, int] = {}
        for a, b, size in SequenceMatcher(None, base, other).get_matching_blocks():
            for k in range(size):
                mapping[a + k] = b + k
        return mapping

    ours_at, theirs_at = index_map(ours), index_map(theirs)
    anchors = sorted(set(ours_at) & set(theirs_at))

    merged: list[str] = []
    b = o = t = 0
    for i in [*anchors, len(base)]:
        oi = ours_at.get(i, len(ours))
        ti = theirs_at.get(i, len(theirs))
        base_seg, our_seg, their_seg = base[b:i], ours[o:oi], theirs[t:ti]
        if our_seg == base_seg:
            merged += their_seg
        elif their_seg == base_seg or our_seg == their_seg:
            merged += our_seg
        else:
            merged += their_seg + our_seg  # both rewrote it; keep both
        if i < len(base):
            merged.append(base[i])
            b, o, t = i + 1, oi + 1, ti + 1
    return merged


def merge_notes(base: str, ours: str, theirs: str) -> str:
    """Notes with both sides' edits since ``base``."""
    return "\n".join(
        _merge_lines(base.splitlines(), ours.splitlines(), theirs.splitlines())
    ).strip()
