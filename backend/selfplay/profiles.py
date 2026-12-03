"""Model profiles for self-play (selfplay.md §2, §7.1): selfplay/profiles.yaml, read once per run.

    profile          provider, endpoint, model, where its key comes from, an estimated price
    engines          named engine setups: which profile each engine role uses. A session is played on the
                     engine its manifest entry names; `apply_engine_roles(engine)` writes that setup into the
                     environment (overriding backend/.env) before any role client exists
    plan             what `manifest` deals out: each engine's share of a round and its player models
    players          player clients built straight from a profile, one per session
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from engine.llm import ROLES, LLMClient, LLMConfig, load_env, reset_clients
from engine.llm.client import CLI_PROVIDERS, ROLE_MAX_TOKENS

PROFILES_FILE = Path(__file__).resolve().parent / "profiles.yaml"
#: a teammate's own profiles and engine setups (gitignored, so the tree stays clean): the same `profiles:` and
#: `engines:` sections as profiles.yaml, added to it. This is how a model nobody planned for gets played.
LOCAL_FILE = Path(__file__).resolve().parent / "profiles.local.yaml"
#: what a setup with a command-line role gets when it sets no timeouts of its own: such a call starts an
#: agent process and takes several times as long as an HTTP request
CLI_ENGINE_ENV = {"NARRATOR_TURN_BUDGET_S": 420, "LLM_TIMEOUT_NARRATOR_FALLBACK": 120, "LLM_CLI_CONCURRENCY": 4}
CLI_ENGINE_CONCURRENCY = 3
ENGINE_ROLE_NAMES = ("review", "narrator", "guard", "tension", "scorer", "options", "proposer")


@dataclass
class Profile:
    name: str
    provider: str
    model: str = ""
    base_url: str | None = None
    key_env: list[str] = field(default_factory=list)
    #: USD per million tokens, {input, output}
    price: dict[str, float] = field(default_factory=dict)
    #: sessions of this player model at once (None = no limit of its own)
    concurrency: int | None = None
    #: the key once found: applying an engine setup rewrites the per-role variables a key may be read from
    _key: str | None = field(default=None, repr=False, compare=False)

    @property
    def is_cli(self) -> bool:
        return self.provider in CLI_PROVIDERS

    def key(self) -> str | None:
        if self._key is None:
            load_env()
            self._key = next((os.environ[k] for k in self.key_env if os.environ.get(k)), None)
        return self._key

    def cost(self, input_tokens: int, output_tokens: int) -> float:
        return (input_tokens * float(self.price.get("input", 0)) + output_tokens * float(self.price.get("output", 0))) / 1e6

    def config(self, role: str, temperature: float, *, cache: bool = False) -> LLMConfig:
        return LLMConfig(
            role=role, provider=self.provider, model=self.model or "default", temperature=temperature,
            max_tokens=ROLE_MAX_TOKENS.get(role, 1200), base_url=self.base_url, api_key=self.key(),
            live=self.provider != "mock", cache=cache,
        )

    def client(self, role: str, temperature: float, *, cache: bool = False, mock_handler=None) -> LLMClient:
        return LLMClient(self.config(role, temperature, cache=cache), mock_handler)


#: the only settings an engine setup may put into the environment besides its models
ENGINE_ENV = ("NARRATOR_TURN_BUDGET_S", "LLM_CLI_CONCURRENCY")
ENGINE_ENV_PREFIXES = ("LLM_TIMEOUT_",)


class Profiles:
    def __init__(self, data: dict[str, Any] | None = None, path: Path = PROFILES_FILE):
        raw = path.read_text(encoding="utf-8") if data is None else None
        self.data: dict[str, Any] = data if data is not None else yaml.safe_load(raw)
        self.hash = hashlib.sha256((raw or json.dumps(self.data, sort_keys=True)).encode("utf-8")).hexdigest()[:12]
        #: names that come from profiles.local.yaml, for the record
        self.local: list[str] = []
        if data is None and path == PROFILES_FILE and LOCAL_FILE.exists():
            extra = yaml.safe_load(LOCAL_FILE.read_text(encoding="utf-8")) or {}
            for section in ("profiles", "engines"):
                for name, spec in (extra.get(section) or {}).items():
                    self.data.setdefault(section, {})[name] = spec
                    self.local.append(f"{section}.{name}")
        self.profiles = {name: Profile(name, **spec) for name, spec in (self.data.get("profiles") or {}).items()}
        self.profiles.setdefault("mock", Profile("mock", "mock", "mock"))
        self.engines: dict[str, dict[str, Any]] = self.data.get("engines") or {}
        if not self.engines:
            raise ValueError("profiles.yaml: no `engines`")
        #: the offline judge (annotation.md): never called while a session is played
        self.judge: str | None = self.data.get("judge")
        self.plan: dict[str, Any] = self.data.get("plan") or {}
        self.dm: list[dict[str, Any]] = self.data.get("dm") or []
        self.run: dict[str, Any] = self.data.get("run") or {}
        for engine, spec in self.engines.items():
            roles = spec.get("roles") or {}
            missing = [r for r in ROLES if r not in roles and r not in ("selfplay", "judge")]
            if missing:
                raise ValueError(f"profiles.yaml: engine {engine!r} names no profile for {', '.join(missing)}")
            for role, name in roles.items():
                if role not in ROLES:
                    raise ValueError(f"profiles.yaml: engine {engine!r}: unknown engine role {role!r}")
                self[name]
            for name in spec.get("narrator_fallback") or []:
                self[name]
            for key in spec.get("env") or {}:
                if key not in ENGINE_ENV and not key.startswith(ENGINE_ENV_PREFIXES):
                    raise ValueError(f"profiles.yaml: engine {engine!r} may not set {key}")
        if self.judge:
            self[self.judge]
        for engine, spec in (self.plan.get("engines") or {}).items():
            self.engine(engine)
            for name in spec.get("players") or {}:
                self[name]

    def __getitem__(self, name: str) -> Profile:
        if name not in self.profiles:
            raise KeyError(f"profiles.yaml has no profile {name!r}")
        return self.profiles[name]

    # -- engines ------------------------------------------------------------------------------------------
    @property
    def default_engine(self) -> str:
        return next(iter(self.engines))

    def engine(self, name: str | None = None) -> dict[str, Any]:
        name = name or self.default_engine
        if name not in self.engines:
            raise KeyError(f"profiles.yaml has no engine {name!r} (it has {', '.join(self.engines)})")
        return self.engines[name]

    def add_uniform_engine(self, profile: str) -> str:
        """An engine setup with every role on one profile, made on the spot (`run --engine-model`); returns
        its name."""
        self[profile]
        name = f"all-{profile}"
        self.engines.setdefault(name, {"roles": dict.fromkeys(ENGINE_ROLE_NAMES, profile), "narrator_fallback": [profile, profile]})
        return name

    def uses_cli(self, engine: str | None = None) -> bool:
        return any(self[n].is_cli for n in self.roles_of(engine).values())

    def env_of(self, engine: str | None = None) -> dict[str, Any]:
        spec = self.engine(engine)
        return dict(spec["env"]) if "env" in spec else dict(CLI_ENGINE_ENV) if self.uses_cli(engine) else {}

    def concurrency_of(self, engine: str | None = None) -> int:
        return int(self.engine(engine).get("concurrency") or (CLI_ENGINE_CONCURRENCY if self.uses_cli(engine) else self.run.get("concurrency", 6)))

    def roles_of(self, engine: str | None = None) -> dict[str, str]:
        """{engine role: profile name} of one engine setup."""
        return dict(self.engine(engine).get("roles") or {})

    def models_of(self, engine: str | None = None) -> dict[str, str]:
        """{engine role: "provider:model"}: what a session of this engine is recorded and checked against."""
        return {r: f"{self[n].provider}:{self[n].model or 'default'}" for r, n in self.roles_of(engine).items()}

    @property
    def engine_roles(self) -> dict[str, str]:
        """The default engine's roles plus the judge: what the offline tools (ml/m1/judge.py) look up."""
        return {**self.roles_of(), **({"judge": self.judge} if self.judge else {})}

    # -- the round plan -----------------------------------------------------------------------------------
    def engine_shares(self) -> dict[str, float]:
        shares = {e: float(spec.get("share", 0)) for e, spec in (self.plan.get("engines") or {}).items()}
        shares = {e: v for e, v in shares.items() if v > 0} or {self.default_engine: 1.0}
        total = sum(shares.values())
        return {e: v / total for e, v in shares.items()}

    def player_shares(self, engine: str | None = None) -> dict[str, float]:
        """The player models of one engine's sessions and their shares."""
        engine = engine or self.default_engine
        shares = {p: float(v) for p, v in (((self.plan.get("engines") or {}).get(engine) or {}).get("players") or {}).items() if float(v) > 0}
        if not shares:
            raise ValueError(f"profiles.yaml: plan.engines.{engine} names no players")
        total = sum(shares.values())
        return {k: v / total for k, v in shares.items()}

    def needed_profiles(self, engine: str) -> set[str]:
        """Every profile a session of this engine can call: its roles, its fallbacks, its players."""
        spec = self.engine(engine)
        players = set(((self.plan.get("engines") or {}).get(engine) or {}).get("players") or {})
        return set(self.roles_of(engine).values()) | set(spec.get("narrator_fallback") or []) | players

    def apply_engine_roles(self, engine: str | None = None, *, cache: bool = True) -> None:
        """Point every engine role at its profile in the named engine setup, through the environment the role
        clients read, and switch them live. Roles mapped to `mock` stay on their mock. Clears the role
        clients built so far, so the next session's roles are built from this setup."""
        roles = {**self.roles_of(engine), **({"judge": self.judge} if self.judge else {})}
        for p in self.profiles.values():
            p.key()  # read every key before the role variables below are replaced
        env: dict[str, str] = {}
        live = []
        for role, name in roles.items():
            p = self[name]
            key = role.upper()
            env[f"LLM_PROVIDER_{key}"] = p.provider
            env[f"LLM_MODEL_{key}"] = p.model or "default"
            env[f"LLM_BASE_URL_{key}"] = p.base_url or ""
            env[f"LLM_API_KEY_{key}"] = p.key() or ""
            if p.provider != "mock":
                live.append(role)
        env["LLM_LIVE_ROLES"] = ",".join(live)
        env["LLM_CACHE"] = "1" if cache else "0"
        env["LLM_FALLBACK_NARRATOR"] = ",".join(self._fallback_items(engine))
        env.update({k: str(v) for k, v in self.env_of(engine).items()})
        stale = ("LLM_PROVIDER_", "LLM_MODEL_", "LLM_BASE_URL_", "LLM_API_KEY_", "LLM_FALLBACK_", *ENGINE_ENV_PREFIXES)
        for k in [k for k in os.environ if k.startswith(stale) or k in ENGINE_ENV]:
            del os.environ[k]
        os.environ.update(env)
        reset_clients()

    def _fallback_items(self, engine: str | None = None) -> list[str]:
        """LLM_FALLBACK_NARRATOR borrows other roles' endpoints: each fallback profile is named through an
        engine role on the same endpoint and key, with its own model."""
        roles = self.roles_of(engine)
        out = []
        for name in self.engine(engine).get("narrator_fallback") or []:
            p = self[name]
            role = next((r for r, n in roles.items()
                         if self[n].provider == p.provider and self[n].base_url == p.base_url and self[n].key_env == p.key_env), None)
            if role is None:
                role = next((r for r, n in roles.items() if self[n].provider == p.provider and self[n].base_url == p.base_url), None)
            if role is not None:
                out.append(f"{role}:{p.model}")
        return out

    def price_of(self, provider: str, model: str) -> Profile | None:
        return next((p for p in self.profiles.values() if p.provider == provider and (p.model or "default") == model), None) or next(
            (p for p in self.profiles.values() if p.provider == provider and p.is_cli), None
        )
