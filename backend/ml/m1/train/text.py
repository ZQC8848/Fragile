"""The model input text of one candidate, fitted to a token budget (C-LoRA). Standard library only, so it is
tested without torch."""

from __future__ import annotations

from collections.abc import Callable

RECENT = "\n[RECENT]\n"


def fit_prompt(prompt: str, cand: str, count: Callable[[str], int], max_len: int) -> str:
    """The packet + "[CANDIDATE]" + the candidate, dropping the oldest [RECENT] turns until `count` of the text
    is at most max_len (annotation.md §4: cut from the earliest turn). The state card, the ledger, this turn's
    input and the candidate always stay."""
    head, sep, recent = prompt.partition(RECENT)
    blocks: list[list[str]] = []
    for line in recent.split("\n") if sep else []:
        if line.startswith("Turn ") or not blocks:
            blocks.append([line])
        else:
            blocks[-1].append(line)

    def text(bs: list[list[str]]) -> str:
        body = head + (RECENT + "\n".join(line for b in bs for line in b) if sep else "")
        return f"{body}\n\n[CANDIDATE]\n{cand}"

    while len(blocks) > 1 and count(text(blocks)) > max_len:
        blocks.pop(0)  # the last block (this turn's input) always stays
    return text(blocks)
