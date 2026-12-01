"""Pack a shard's finished sessions into the repository, and check a round (selfplay.md §7.1).

    data/selfplay/<round>/<shard>/<session>.tar.gz    one per finished session (plain git, not LFS)

The archives are byte-for-byte reproducible (sorted members, zeroed times and owners), so packing again after
a resume rewrites only the new sessions' files and git sees no change in the others.

`check` accepts a round when every archive belongs to its manifest and to the shard it sits in, appears once,
is finished, and was played with the manifest's prompt and generator versions: the things that decide
whether sessions can be used together. A session played off the round's tag or on a tree with uncommitted
changes is accepted and listed as a warning (`--strict` makes it an error); the warning tells apart changes
to prompts, story data or engine code from the rest. The engine setup and the player model are the runner's choice: the
manifest's are the plan, and `check` only reports what was played (`played`, `off_plan`) and warns when one
setup name stands for different models on different machines. Missing sessions are listed; `--complete`
makes them an error.
"""

from __future__ import annotations

import gzip
import io
import json
import subprocess
import tarfile
from pathlib import Path
from typing import Any

from engine.paths import DATA_DIR, REPO_ROOT

from .manifest import MANIFESTS_DIR, load
from .run import FINAL, RAW_DIR, session_status

PACKS_DIR = DATA_DIR / "selfplay"
MEMBERS = ("persona.json", "selfplay.json", "player.jsonl", "turns.jsonl", "decisions.jsonl", "events.jsonl", "session.json")


def pack_session(src: Path, dest: Path) -> Path:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name in MEMBERS:
            f = src / name
            if not f.exists():
                continue
            data = f.read_bytes()
            ti = tarfile.TarInfo(f"{src.name}/{name}")
            ti.size, ti.mtime, ti.mode, ti.uid, ti.gid, ti.uname, ti.gname = len(data), 0, 0o644, 0, 0, "", ""
            tar.addfile(ti, io.BytesIO(data))
    dest.parent.mkdir(parents=True, exist_ok=True)
    out = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=0, compresslevel=9) as gz:
        gz.write(buf.getvalue())
    if not dest.exists() or dest.read_bytes() != out.getvalue():
        dest.write_bytes(out.getvalue())
    return dest


def pack_shard(manifest: dict[str, Any], *, raw_dir: Path = RAW_DIR, packs_dir: Path = PACKS_DIR) -> dict[str, Any]:
    shard = manifest.get("shard") or "all"
    src_root = Path(raw_dir) / manifest["round"] / shard
    dest_root = Path(packs_dir) / manifest["round"] / shard
    packed, unfinished = [], []
    for entry in manifest["sessions"]:
        src = src_root / entry["id"]
        if session_status(src) in FINAL:
            pack_session(src, dest_root / f"{entry['id']}.tar.gz")
            packed.append(entry["id"])
        else:
            unfinished.append(entry["id"])
    return {"dir": str(dest_root), "packed": len(packed), "unfinished": unfinished}


def read_pack(path: Path) -> dict[str, Any]:
    """{member name: parsed content}; .jsonl members become lists."""
    out: dict[str, Any] = {}
    with tarfile.open(path, "r:gz") as tar:
        for m in tar.getmembers():
            f = tar.extractfile(m)
            if f is None:
                continue
            name = m.name.split("/", 1)[-1]
            text = f.read().decode("utf-8")
            out[name] = [json.loads(x) for x in text.splitlines() if x.strip()] if name.endswith(".jsonl") else json.loads(text)
    return out


def _unexpected_models(info: dict[str, Any]) -> list[str]:
    """`provider:asked -> reported` for every command-line model whose reported name does not contain the
    one asked for (an alias or a silent substitution). An unnamed default is not checked."""
    out = []
    for key, row in ((info.get("usage") or {}).get("by_model") or {}).items():
        asked = key.split(":", 1)[-1]
        if asked in ("", "default"):
            continue
        # the command line also runs a small helper model on some calls: only a missing asked-for model counts
        if row.get("reported_models") and not any(asked in m or m in asked for m in row["reported_models"]):
            out.append(f"{key} -> {'/'.join(row['reported_models'])}")
    return out


def tag_commit(tag: str) -> str | None:
    r = subprocess.run(["git", "rev-list", "-n", "1", tag], cwd=REPO_ROOT, capture_output=True, text=True, check=False)
    return r.stdout.strip() or None


#: tracked paths whose change alters what a session is made of; anything else (a launch file, notes) does not
MATERIAL = ("backend/prompts/", "backend/data/", "backend/engine/", "backend/app/", "backend/selfplay/", "schemas/")


def check_round(round_name: str, *, manifests_dir: Path = MANIFESTS_DIR, packs_dir: Path = PACKS_DIR, complete: bool = False,
                commit: str | None = None, strict: bool = False) -> dict[str, Any]:
    """`commit` overrides the tag's commit (tests); without either, the commit check is skipped with a warning."""
    mdir = Path(manifests_dir) / round_name
    manifest = load(mdir / "manifest.json")
    shard_of = {}
    entry_of = {}
    for f in sorted(mdir.glob("shard-*.json")):
        for s in load(f)["sessions"]:
            shard_of[s["id"]] = f.stem
            entry_of[s["id"]] = s
    expected = commit or tag_commit(manifest["tag"])
    # commits a round also accepts: earlier positions of its tag that differ only in the runner, not in
    # anything a session is made of (engine, prompts, story data)
    accepted = {expected, *(manifest.get("accepted_commits") or [])}
    played: dict[str, int] = {}
    off_plan: list[str] = []
    models: dict[str, set[str]] = {}
    problems: list[str] = []
    warnings: list[str] = []
    if expected is None:
        warnings.append(f"no git tag {manifest['tag']}: commits not checked")
    # a round the manifest declares non-standard (another model setup, run with --allow-dirty) is kept apart
    # from the standard rounds by its name; its uncommitted tree is then a warning, not a rejection
    nonstandard = manifest.get("nonstandard")
    dirty: list[str] = []
    material: list[str] = []
    off_tag: dict[str, list[str]] = {}
    if nonstandard:
        warnings.append(f"non-standard round, do not pool with the standard rounds: {nonstandard}")
    seen: dict[str, Path] = {}
    statuses: dict[str, int] = {}
    for path in sorted((Path(packs_dir) / round_name).glob("*/*.tar.gz")):
        sid = path.name.removesuffix(".tar.gz")
        if sid in seen:
            problems.append(f"{sid}: packed twice ({seen[sid].parent.name}, {path.parent.name})")
            continue
        seen[sid] = path
        if sid not in shard_of:
            problems.append(f"{sid}: not in the {round_name} manifest")
            continue
        if path.parent.name != shard_of[sid]:
            problems.append(f"{sid}: in {path.parent.name}, belongs to {shard_of[sid]}")
        try:
            info = read_pack(path).get("selfplay.json") or {}
        except (tarfile.TarError, OSError, json.JSONDecodeError) as e:
            problems.append(f"{sid}: unreadable archive ({e})")
            continue
        statuses[info.get("status", "?")] = statuses.get(info.get("status", "?"), 0) + 1
        if info.get("status") not in FINAL:
            problems.append(f"{sid}: status {info.get('status')!r} is not final")
        git = info.get("git") or {}
        # off the tag or on a changed tree: accepted and pointed out (an error only with --strict). What makes
        # sessions incomparable, changed prompts or a changed persona generator, is checked just below.
        if expected is not None and git.get("commit") not in accepted:
            if strict:
                problems.append(f"{sid}: played at {str(git.get('commit'))[:10]}, the round's tag is {expected[:10]}")
            else:
                off_tag.setdefault(str(git.get("commit"))[:10], []).append(sid)
        if git.get("dirty"):
            if strict and not nonstandard:
                problems.append(f"{sid}: played on a working tree with uncommitted changes")
            else:
                dirty.append(sid)
                if "changed" not in git or any(f.startswith(MATERIAL) for f in git["changed"]):
                    material.append(sid)
        if info.get("prompt_versions") != manifest["prompt_versions"]:
            problems.append(f"{sid}: prompt versions {info.get('prompt_versions')} differ from the manifest's")
        if info.get("generator_version") != manifest["generator_version"]:
            problems.append(f"{sid}: persona generator v{info.get('generator_version')}, manifest v{manifest['generator_version']}")
        # the manifest's engine and player are the plan; whoever ran the session may have chosen others.
        # Neither is a problem: the record says what was played, and the mix is reported below.
        entry = entry_of[sid]
        key = f"{info.get('engine', '?')} / {info.get('player_profile', '?')}"
        played[key] = played.get(key, 0) + 1
        if (info.get("engine"), info.get("player_profile")) != (entry.get("engine", info.get("engine")), entry["player_profile"]):
            off_plan.append(sid)
        for name, model in (info.get("engine_roles") or {}).items():
            models.setdefault(f"{info.get('engine', '?')}.{name}", set()).add(model)
        reported = _unexpected_models(info)
        if reported:
            warnings.append(f"{sid}: the command line reports models that were not asked for: {', '.join(reported)}")
    if dirty:
        warnings.append(f"{len(dirty)} sessions played on a working tree with uncommitted changes"
                        + (f"; {len(material)} of them with changes to prompts, story data or engine code (or unlisted changes): "
                           f"{', '.join(material[:8])}{' ...' if len(material) > 8 else ''}" if material else ""))
    for c, ids in sorted(off_tag.items()):
        warnings.append(f"{len(ids)} sessions played at {c}, not at the round's tag {expected[:10]}: {', '.join(ids[:8])}{' ...' if len(ids) > 8 else ''}")
    missing = sorted(set(shard_of) - set(seen))
    if complete and missing:
        problems.append(f"{len(missing)} sessions missing")
    by_shard: dict[str, int] = {}
    for sid in missing:
        by_shard[shard_of[sid]] = by_shard.get(shard_of[sid], 0) + 1
    for name, got in sorted(models.items()):
        if len(got) > 1:
            warnings.append(f"{name} is not one model across the round: {', '.join(sorted(got))} (split by the recorded model, not by the setup name)")
    return {"round": round_name, "ok": not problems, "packed": len(seen), "expected": len(shard_of), "statuses": statuses,
            "played": dict(sorted(played.items())), "off_plan": len(off_plan),
            "missing": missing, "missing_by_shard": by_shard, "problems": problems, "warnings": warnings}
