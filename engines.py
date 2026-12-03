"""Review engines for the Controls Submittal Review Agent.

Two backends, picked with --backend (or "backend" in api_config.json):
  ollama   the local model through Ollama on this machine (default, free);
           the model is model_name in review_config.json (gemma3:4b) unless --model names another
  claude   Claude through the Anthropic API (opt-in); --model claude-haiku-5-5, claude-sonnet-5-5
           or claude-opus-5-5 (default: claude_model in api_config.json)
The v2 flag --engine gemma3:4b | claude-haiku | claude-sonnet still works and maps onto these.

Every backend gets the same prompt text and the same reply schema, and every
reply goes through the same code checks in the agent. The Claude backend differs
only in transport: the instructions go in a cached system block (prompt caching
on), the reply format goes in output_config.format, and each call is priced
from its usage and written to a spend ledger. A hard stop refuses any call
that could take the total past the spend cap in api_config.json.

The API key comes from the ANTHROPIC_API_KEY environment variable. It is never
printed, logged or written to any file by this code.

Privacy: v1 never sent anything off the machine. The Claude engines keep that
the default: they only run on the frozen public and synthetic test sets unless
the caller passes allow_cloud=True (the --allow-cloud flag).
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field

import submittal_review as sr

HERE = Path(__file__).resolve().parent
DEFAULT_ENGINE = "gemma3:4b"
ENGINE_CHOICES = ("gemma3:4b", "claude-haiku", "claude-sonnet")  # the v2 --engine flag, kept as it was
CLAUDE_MODELS = {"claude-haiku": "claude-haiku-5-5", "claude-sonnet": "claude-sonnet-5-5"}
BACKENDS = ("ollama", "claude")
DEFAULT_BACKEND = "ollama"
# USD per million tokens, Anthropic first-party API list prices, read from
# https://platform.claude.com/docs/en/about-claude/pricing on 2026-12-03 (global routing, standard speed).
# Cache writes are the 5 minute TTL price (1.25x input). Cache reads are 0.1x input on Haiku 5.5 and 0.05x on
# Sonnet 5.5 and Opus 5.5. Haiku 5.5 charges the long prices for a request whose prompt is over 100,000 tokens.
PRICES_CHECKED_ON = "2026-12-03"
PRICES_PER_MTOK = {
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_write": 0.125, "cache_read": 0.01,
                         "long_input": 0.50, "long_output": 2.50, "long_threshold": 100_000},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_write": 2.50, "cache_read": 0.10},
    "claude-opus-5-5": {"input": 4.00, "output": 20.00, "cache_write": 5.00, "cache_read": 0.20},
}
CLAUDE_MODEL_IDS = tuple(PRICES_PER_MTOK)
CLAUDE_EFFORT = "medium"  # set explicitly and logged: Haiku 5.5 and Opus 5.5 default to medium, Sonnet 5.5 to high
CLAUDE_MAX_TOKENS = 8000  # thinking plus the JSON reply; a reply cut off here is a failed attempt
TASK_BUDGET_USD = 50.00  # v2 only: the hard stop for the v2 validation task (tools/validate_v2.py and its ledger)
LEDGER = HERE / "validation" / "v2" / "spend_ledger.jsonl"
OLLAMA_NUM_CTX = 8192  # v2 prompts carry a whole section; v1 prompts are unchanged
API_CONFIG = HERE / "api_config.json"


class BudgetExceeded(RuntimeError):
    """The next call could take total Claude spend past the cap; the run stops cleanly before the call."""


# Decision: backend choice, Claude settings and the spend cap live in a config file a person edits, like
# review_config.json; the agent never changes it. The cap counts every call in its ledger, across runs.
class ApiConfig(BaseModel):
    backend: str = Field(default=DEFAULT_BACKEND, pattern="^(ollama|claude)$")
    claude_model: str = "claude-sonnet-5-5"
    claude_effort: str = Field(default=CLAUDE_EFFORT, pattern="^(low|medium|high|xhigh|max)$")
    claude_max_tokens: int = Field(default=CLAUDE_MAX_TOKENS, gt=0, le=64000)
    spend_cap_usd: float = Field(default=30.0, gt=0)
    spend_ledger: str = "benchmarks/public/spend_ledger.jsonl"

    model_config = {"extra": "forbid"}


def load_api_config(path: Optional[Path] = None) -> ApiConfig:
    path = Path(path or API_CONFIG)
    if not path.is_file():
        return ApiConfig()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path.name}: not valid JSON ({exc})") from exc
    cfg = ApiConfig(**data)
    if cfg.claude_model not in PRICES_PER_MTOK:
        raise ValueError(f"{path.name}: claude_model {cfg.claude_model} has no recorded price; "
                         f"choose one of {', '.join(CLAUDE_MODEL_IDS)}")
    return cfg


def ledger_path(api: ApiConfig) -> Path:
    p = Path(api.spend_ledger)
    return p if p.is_absolute() else HERE / p


# Build Guide: v2 cost control
# Decision: one ledger of every Claude call; before a call, reserve its worst case cost and refuse it if the
#           ledger total plus every open reservation plus this worst case would pass the cap
class SpendGuard:
    def __init__(self, ledger: Path = LEDGER, cap_usd: float = TASK_BUDGET_USD) -> None:
        self.ledger, self.cap = Path(ledger), float(cap_usd)
        self._lock = threading.Lock()
        self._reserved = 0.0

    def spent(self, run: str | None = None) -> float:
        """Total spend in the ledger, or only the entries one run wrote when run is given."""
        if not self.ledger.is_file():
            return 0.0
        total = 0.0
        for line in self.ledger.read_text(encoding="utf-8").splitlines():
            if line.strip():
                entry = json.loads(line)
                if run is None or entry.get("run") == run:
                    total += float(entry.get("cost_usd", 0.0))
        return total

    def remaining(self) -> float:
        return self.cap - self.spent()

    def reserve(self, worst_usd: float) -> None:
        with self._lock:
            spent = self.spent()  # re-read so spend from earlier runs always counts
            if spent + self._reserved + worst_usd > self.cap:
                raise BudgetExceeded(f"hard stop: spent ${spent:.4f} of ${self.cap:.2f}; the next call could cost up to "
                                     f"${worst_usd:.4f}, which would pass the budget")
            self._reserved += worst_usd

    def release(self, worst_usd: float) -> None:
        with self._lock:
            self._reserved = max(0.0, self._reserved - worst_usd)

    def record(self, entry: dict, worst_usd: float) -> None:
        with self._lock:
            self._reserved = max(0.0, self._reserved - worst_usd)
            self.ledger.parent.mkdir(parents=True, exist_ok=True)
            with self.ledger.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, sort_keys=True) + "\n")


def cost_usd(model: str, usage: Any) -> float:
    """Price one call from its usage block. Unknown models cost nothing here and are refused earlier."""
    pr = PRICES_PER_MTOK[model]
    fresh = int(getattr(usage, "input_tokens", 0) or 0)
    write = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
    read = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
    out = int(getattr(usage, "output_tokens", 0) or 0)
    inp, outp = pr["input"], pr["output"]
    if "long_threshold" in pr and fresh + write + read > pr["long_threshold"]:
        inp, outp = pr["long_input"], pr["long_output"]
    return (fresh * inp + write * pr["cache_write"] * inp / pr["input"] + read * pr["cache_read"] * inp / pr["input"]
            + out * outp) / 1_000_000


def strict_schema(schema: dict) -> dict:
    """The same reply schema, in the subset structured outputs accept: every object closed, no length limits."""
    drop = {"title", "default", "minLength", "maxLength", "minimum", "maximum", "minItems", "maxItems"}

    def walk(node):
        if isinstance(node, dict):
            out = {k: walk(v) for k, v in node.items() if k not in drop}
            if out.get("type") == "object":
                out["additionalProperties"] = False
                out.setdefault("required", list(out.get("properties", {})))
            return out
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node
    return walk(json.loads(json.dumps(schema)))


# Build Guide: v2 privacy
# Decision: a cloud engine runs only on frozen public or synthetic test sets unless the person passes --allow-cloud
def frozen_public_set(folder: Path) -> bool:
    folder = Path(folder)
    if sr.run_identity(folder)["full_text_logging"]:  # a frozen v1 fixture or evaluation set
        return True
    if public_benchmark_submittal(folder):
        return True
    manifest = HERE / "validation" / "v2" / "datasets_v2.json"
    if not manifest.is_file():
        return False
    man = json.loads(manifest.read_text(encoding="utf-8"))
    hashes = {}
    for name in ("spec.txt", "submittal_sequence.txt", "submittal_points.csv", "drawing_list.csv"):
        p = folder / name
        if not p.is_file():
            return False
        hashes[name] = hashlib.sha256(p.read_bytes()).hexdigest()
    for case in man.get("cases", {}).values():
        for twin in ("seeded", "clean"):
            if all(case["files"].get(f"{twin}/{n}") == h for n, h in hashes.items()):
                return True
    return False


PUBLIC_BENCH_MANIFEST = HERE / "benchmarks" / "public" / "manifest.json"


def public_benchmark_submittal(folder: Path) -> bool:
    """True when every file in the folder matches the frozen public benchmark manifest byte for byte."""
    folder = Path(folder)
    if not PUBLIC_BENCH_MANIFEST.is_file() or not folder.is_dir():
        return False
    entry = json.loads(PUBLIC_BENCH_MANIFEST.read_text(encoding="utf-8")).get("submittals", {}).get(folder.name)
    if not entry:
        return False
    files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir() if p.is_file()}
    return bool(files) and all(entry["files"].get(n) == h for n, h in files.items())


def check_cloud_allowed(engine: str, folder: Path, allow_cloud: bool) -> None:
    cloud = engine in CLAUDE_MODELS or engine in PRICES_PER_MTOK or engine == "claude"
    if cloud and not allow_cloud and not frozen_public_set(folder):
        raise ValueError(f"{engine} sends the package to the Anthropic API. {Path(folder).name} is not a frozen public "
                         "or synthetic test set, so it stays on this machine. Pass --allow-cloud to send it anyway.")


# ---------------------------------------------------------------------------
# Local engine: gemma3:4b through Ollama
# ---------------------------------------------------------------------------
class OllamaEngine(sr.OllamaClient):
    """The v1 Ollama client (localhost only, temperature from the config) plus a v2 generate() call."""

    engine = "gemma3:4b"

    def generate(self, system: str, user: str, schema: dict, tag: str = "", prefix: str = "") -> str:
        payload = {"model": self.config.model_name, "system": system, "prompt": prefix + user, "stream": False,
                   "format": strict_schema(schema), "options": {"temperature": self.config.temperature,
                                                                "num_ctx": OLLAMA_NUM_CTX}}
        limit = self.config.model_timeout_seconds
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(self._call, "/api/generate", payload, limit + 5)
        try:
            body = future.result(timeout=limit)
            self.last_usage = {"prompt_tokens": body.get("prompt_eval_count"), "reply_tokens": body.get("eval_count"),
                               "cost_usd": 0.0}
            return body["response"]
        except FutureTimeout:
            raise TimeoutError(f"no reply within {limit} seconds") from None
        finally:
            pool.shutdown(wait=False, cancel_futures=True)


# ---------------------------------------------------------------------------
# Cloud backend: Claude Haiku 5.5, Sonnet 5.5 and Opus 5.5 through the Anthropic API
# ---------------------------------------------------------------------------
KEY_HELP = ("ANTHROPIC_API_KEY is not set in the environment, so the Claude backend cannot run. Set it in your own "
            "terminal, never in a file in this repository: PowerShell for this window only: $env:ANTHROPIC_API_KEY = "
            "'<your key>'; or for every new window: setx ANTHROPIC_API_KEY \"<your key>\" and open a new terminal. "
            "Then run again. The key is never printed, logged or written to any file.")


class ClaudeEngine:
    """Claude through the Anthropic SDK. The client is injectable so tests run with the API mocked."""

    def __init__(self, engine: str, config: sr.ReviewConfig, guard: Optional[SpendGuard] = None, client: Any = None,
                 effort: str = CLAUDE_EFFORT, max_tokens: int = CLAUDE_MAX_TOKENS, run_label: str = "") -> None:
        model = CLAUDE_MODELS.get(engine, engine)  # a v2 engine name or a Claude model ID
        if model not in PRICES_PER_MTOK:
            raise ValueError(f"unknown Claude model {engine}; choose one of {', '.join(CLAUDE_MODEL_IDS)}")
        self.engine, self.model = engine, model
        self.name = f"anthropic:{self.model}"
        self.model_digest = f"{self.model} (effort {effort}, max_tokens {max_tokens})"
        self.config, self.guard = config, guard or SpendGuard()
        self.effort, self.max_tokens, self.run_label = effort, max_tokens, run_label
        self._client = client
        self.last_usage: Optional[dict] = None
        self.context = ""  # set by the caller to the case and item being checked, for the ledger

    def preflight(self) -> None:
        if self._client is None:
            if not os.environ.get("ANTHROPIC_API_KEY"):
                raise sr.ModelUnavailableError(KEY_HELP)
            import anthropic
            self._client = anthropic.Anthropic(timeout=float(self.config.model_timeout_seconds), max_retries=2)
        if self.guard.remaining() <= 0:
            raise BudgetExceeded(f"hard stop: the ${self.guard.cap:.2f} budget is already spent")

    def _worst_case(self, text: str) -> float:
        pr = PRICES_PER_MTOK[self.model]
        tokens_in = len(text.encode("utf-8"))  # bytes never undercount tokens, so the estimate fails safe
        return (tokens_in * pr.get("long_input", pr["input"]) * 1.25
                + self.max_tokens * pr.get("long_output", pr["output"])) / 1_000_000

    def generate(self, system: Optional[str], user: str, schema: dict, tag: str = "", prefix: str = "") -> str:
        """prefix: text that opens the user turn and repeats across calls (the v2-p2 specification reference); it is
        sent as its own cached block. The model reads exactly prefix + user, the same text the local engine gets."""
        if self._client is None:
            self.preflight()
        worst = self._worst_case((system or "") + prefix + user)
        self.guard.reserve(worst)
        content = ([{"type": "text", "text": prefix, "cache_control": {"type": "ephemeral"}}, {"type": "text", "text": user}]
                   if prefix else user)
        kwargs = dict(model=self.model, max_tokens=self.max_tokens,
                      messages=[{"role": "user", "content": content}],
                      output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": strict_schema(schema)}})
        if system:
            kwargs["system"] = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
        else:
            kwargs["cache_control"] = {"type": "ephemeral"}
        started = time.monotonic()
        try:
            resp = self._client.messages.create(**kwargs)
        except BaseException:
            self.guard.release(worst)
            raise
        usage = resp.usage
        cost = cost_usd(self.model, usage)
        entry = {"at": datetime.now().isoformat(timespec="seconds"), "engine": self.engine, "model": self.model,
                 "run": self.run_label, "item": tag or self.context, "seconds": round(time.monotonic() - started, 2),
                 "input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
                 "cache_creation_input_tokens": int(getattr(usage, "cache_creation_input_tokens", 0) or 0),
                 "cache_read_input_tokens": int(getattr(usage, "cache_read_input_tokens", 0) or 0),
                 "output_tokens": int(getattr(usage, "output_tokens", 0) or 0), "stop_reason": resp.stop_reason,
                 "request_id": getattr(resp, "_request_id", None) or getattr(resp, "id", None), "cost_usd": round(cost, 8)}
        self.guard.record(entry, worst)
        self.last_usage = {k: entry[k] for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens",
                                                 "output_tokens", "cost_usd")}
        if resp.stop_reason == "refusal":
            raise RuntimeError("the model declined to answer (stop_reason refusal)")
        if resp.stop_reason == "max_tokens":
            raise RuntimeError(f"reply cut off at max_tokens {self.max_tokens}")
        return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")

    def classify(self, item: "sr.FindingWithContext", prompt: str) -> str:
        """The v1 N7 call: the same prompt and the same reply format the Ollama client sends."""
        return self.generate(None, prompt, sr.reply_schema(sr.allowed_verdicts(item)), tag=item.finding.finding_id)


def make_engine(engine: str, config: sr.ReviewConfig, ollama_url: str = sr.DEFAULT_OLLAMA_URL,
                guard: Optional[SpendGuard] = None, client: Any = None, run_label: str = ""):
    if engine == "gemma3:4b":  # the local engine runs the configured Ollama model (gemma3:4b unless a config says otherwise)
        return OllamaEngine(config, ollama_url)
    if engine in CLAUDE_MODELS:
        return ClaudeEngine(engine, config, guard=guard, client=client, run_label=run_label)
    raise ValueError(f"unknown engine {engine}; choose one of {', '.join(ENGINE_CHOICES)}")


# ---------------------------------------------------------------------------
# Backend choice: --backend ollama|claude and --model, shared by every entry point
# ---------------------------------------------------------------------------
def add_backend_args(ap) -> None:
    ap.add_argument("--backend", choices=BACKENDS, default=None,
                    help="ollama (local, default) or claude (Anthropic API); default from api_config.json")
    ap.add_argument("--model", default=None,
                    help="model for the backend: an Ollama model name (default model_name in review_config.json) or "
                         f"a Claude model ({', '.join(CLAUDE_MODEL_IDS)}; default claude_model in api_config.json)")
    ap.add_argument("--api-config", default=str(API_CONFIG), help="backend, Claude and spend cap settings")


def resolve_backend(backend: Optional[str], model: Optional[str], config: sr.ReviewConfig,
                    api: Optional[ApiConfig] = None) -> tuple[str, str]:
    """(backend, model) after flags and config. Ollama defaults to model_name in review_config.json (gemma3:4b)."""
    api = api or ApiConfig()
    backend = backend or api.backend
    if backend not in BACKENDS:
        raise ValueError(f"unknown backend {backend}; choose one of {', '.join(BACKENDS)}")
    if backend == "ollama":
        if model and model in PRICES_PER_MTOK:
            raise ValueError(f"{model} is a Claude model; pass --backend claude to use it")
        return backend, model or config.model_name
    model = CLAUDE_MODELS.get(model or "", model) or api.claude_model
    if model not in PRICES_PER_MTOK:
        raise ValueError(f"unknown Claude model {model}; choose one of {', '.join(CLAUDE_MODEL_IDS)}")
    return backend, model


def backend_key(backend: str, model: str, config: sr.ReviewConfig) -> str:
    """The name per-backend records use. The default (Ollama with the configured model) keeps the empty key, so the
    files written before backends existed stay the default backend's baseline."""
    if backend == "ollama" and model == config.model_name:
        return ""
    return f"{backend}-{model}".replace(":", "-").replace("/", "-")


def run_guard(api: Optional[ApiConfig] = None) -> SpendGuard:
    api = api or ApiConfig()
    return SpendGuard(ledger_path(api), api.spend_cap_usd)


def make_backend(backend: str, model: str, config: sr.ReviewConfig, ollama_url: str = sr.DEFAULT_OLLAMA_URL,
                 api: Optional[ApiConfig] = None, guard: Optional[SpendGuard] = None, client: Any = None,
                 run_label: str = ""):
    """One engine for a resolved (backend, model). Both backends answer classify() and generate() alike."""
    api = api or ApiConfig()
    if backend == "ollama":
        if model != config.model_name:
            config = config.model_copy(update={"model_name": model})
        eng = OllamaEngine(config, ollama_url)
        eng.engine = model
        return eng
    if backend == "claude":
        return ClaudeEngine(model, config, guard=guard or run_guard(api), client=client, effort=api.claude_effort,
                            max_tokens=api.claude_max_tokens, run_label=run_label)
    raise ValueError(f"unknown backend {backend}; choose one of {', '.join(BACKENDS)}")


def engine_from_args(args, config: sr.ReviewConfig, folder: Path, run_label: str = "", client: Any = None,
                     guard: Optional[SpendGuard] = None):
    """The engine a command line asked for. --backend/--model win; the v2 --engine flag still works; otherwise
    api_config.json decides, and with no api_config.json the backend is Ollama with the configured model."""
    api = load_api_config(Path(getattr(args, "api_config", None) or API_CONFIG))
    backend, model = getattr(args, "backend", None), getattr(args, "model", None)
    legacy = getattr(args, "engine", None)
    if backend is None and model is None and legacy and legacy != DEFAULT_ENGINE:
        backend, model = "claude", CLAUDE_MODELS[legacy]
    backend, model = resolve_backend(backend, model, config, api)
    if backend == "claude":
        check_cloud_allowed(model, Path(folder), bool(getattr(args, "allow_cloud", False)))
    return make_backend(backend, model, config, getattr(args, "ollama_url", sr.DEFAULT_OLLAMA_URL), api=api,
                        guard=guard, client=client, run_label=run_label)


def spend_line(engine: Any) -> str:
    """One line of running spend for a Claude engine; empty for a local engine."""
    guard = getattr(engine, "guard", None)
    if guard is None:
        return ""
    return f"[spend] ${guard.spent():.4f} of the ${guard.cap:.2f} cap spent so far ({guard.ledger.name})"
