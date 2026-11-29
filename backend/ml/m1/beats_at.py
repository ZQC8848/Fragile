"""The beat pool as it was at a session's commit.

A decision logged in a pack names its candidates by id only. Their content (entry openings, intent, steps and
conditional lines) must come from the beat YAML of the commit the session was played at, not from today's files:
beats are revised between rounds (plan.md R26, R28-R35). The YAML is read with `git show <commit>:...` and
compiled by the engine's own loader, so the conditional lines resolve exactly as they did in the session.

When the commit is not in the local clone (a teammate's unpushed commit), the working tree's beats are used and
the pool says so (`source == "worktree"`); the extractor records it.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import yaml

from engine.beats.loader import Beat, compile_beat, load_beats
from engine.beats.pool import BeatPool
from engine.paths import DATA_DIR

from .common import commit_known, git

BEATS_PATH = "backend/data/beats"


@dataclass(frozen=True)
class PoolAt:
    commit: str | None
    source: str  # "git" | "worktree"
    pool: BeatPool

    @property
    def authored(self) -> set[str]:
        return {b.id for b in self.pool.beats if b.origin == "authored"}

    def get(self, beat_id: str) -> Beat | None:
        return self.pool.by_id.get(beat_id)


def _compile_docs(docs: list[tuple[str, dict]]) -> list[Beat]:
    # state_vars=None: the rules were checked against the state schema of their own commit when they ran
    return [compile_beat(doc, None, source=src) for src, doc in docs]


@lru_cache(maxsize=32)
def pool_at(commit: str | None) -> PoolAt:
    if commit_known(commit):
        names = git("ls-tree", "--name-only", f"{commit}:{BEATS_PATH}").stdout.split()
        docs: list[tuple[str, dict]] = []
        for name in sorted(n for n in names if n.endswith((".yaml", ".yml"))):
            text = git("show", f"{commit}:{BEATS_PATH}/{name}").stdout
            raw = yaml.safe_load(text)
            if not raw:
                continue
            for doc in raw if isinstance(raw, list) else [raw]:
                docs.append((f"beats/{name}@{commit[:8]}", doc))
        return PoolAt(commit, "git", BeatPool(_compile_docs(docs)))
    return PoolAt(commit, "worktree", BeatPool(load_beats(DATA_DIR / "beats")))
