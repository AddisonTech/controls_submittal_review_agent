"""Backend tests: --backend ollama|claude and --model, the run spend cap, and per-backend gate baselines.

The Anthropic API is always mocked. No test here calls a real model, Ollama or the API.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "tools"))

import engines as en  # noqa: E402
import spec_review as srv  # noqa: E402
import submittal_review as sr  # noqa: E402
from improve import case_gate, cli  # noqa: E402
from oracle import OracleClient  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
V1_REPLY = json.dumps({"verdict": "unresolved", "supporting_quote": None, "reason": "test"})


class FakeMessages:
    def __init__(self, replies=(), stop="end_turn"):
        self.replies, self.stop, self.calls = list(replies), stop, []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        text = self.replies.pop(0) if self.replies else json.dumps({"issues": []})
        usage = SimpleNamespace(input_tokens=1000, cache_creation_input_tokens=600, cache_read_input_tokens=400,
                                output_tokens=200)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], usage=usage, stop_reason=self.stop,
                               id="msg_test", _request_id="req_test")


def fake_client(replies=(), stop="end_turn"):
    return SimpleNamespace(messages=FakeMessages(replies, stop))


def api(tmp_path, **kw) -> en.ApiConfig:
    return en.ApiConfig(spend_ledger=str(tmp_path / "ledger.jsonl"), **kw)


@pytest.fixture(autouse=True)
def no_key(monkeypatch):
    """No test may reach the real API, even on a machine where the key is set."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


# ---- choosing a backend ---------------------------------------------------------------------

def test_the_default_backend_is_gemma_on_ollama():
    cfg = sr.ReviewConfig()
    assert en.DEFAULT_BACKEND == "ollama" and en.ApiConfig().backend == "ollama"
    assert en.resolve_backend(None, None, cfg) == ("ollama", "gemma3:4b")
    assert en.load_api_config().backend == "ollama"  # the shipped api_config.json keeps the local default
    eng = en.make_backend("ollama", "gemma3:4b", cfg)
    assert isinstance(eng, en.OllamaEngine) and eng.name == "ollama:gemma3:4b"
    assert en.backend_key("ollama", "gemma3:4b", cfg) == ""  # the default keeps the original baseline files


def test_backend_and_model_flags_resolve_to_one_engine():
    cfg = sr.ReviewConfig()
    assert en.resolve_backend("claude", None, cfg) == ("claude", "claude-sonnet-5-5")
    assert en.resolve_backend("claude", "claude-opus-5-5", cfg) == ("claude", "claude-opus-5-5")
    assert en.resolve_backend("claude", "claude-haiku", cfg) == ("claude", "claude-haiku-5-5")  # v2 short names
    assert en.resolve_backend("ollama", "llama3.1:8b", cfg) == ("ollama", "llama3.1:8b")
    assert en.resolve_backend(None, None, cfg, en.ApiConfig(backend="claude", claude_model="claude-haiku-5-5")) == \
        ("claude", "claude-haiku-5-5")
    with pytest.raises(ValueError, match="pass --backend claude"):
        en.resolve_backend("ollama", "claude-opus-5-5", cfg)
    with pytest.raises(ValueError, match="unknown Claude model"):
        en.resolve_backend("claude", "claude-unknown-1", cfg)
    assert en.backend_key("claude", "claude-sonnet-5-5", cfg) == "claude-claude-sonnet-5-5"
    assert en.backend_key("ollama", "llama3.1:8b", cfg) == "ollama-llama3.1-8b"


def test_an_ollama_model_flag_changes_only_the_model_sent():
    eng = en.make_backend("ollama", "llama3.1:8b", sr.ReviewConfig())
    assert eng.config.model_name == "llama3.1:8b" and eng.name == "ollama:llama3.1:8b"
    assert sr.ReviewConfig().model_name == "gemma3:4b"  # the shared config object is not changed


@pytest.mark.parametrize("model", en.CLAUDE_MODEL_IDS)
def test_every_claude_model_gets_the_same_prompt_schema_and_settings(tmp_path, model):
    client = fake_client()
    eng = en.make_backend("claude", model, sr.ReviewConfig(), api=api(tmp_path), client=client)
    assert isinstance(eng, en.ClaudeEngine) and eng.model == model and eng.name == f"anthropic:{model}"
    eng.generate(srv.PROSE_SYSTEM, "USER TEXT", srv.PROSE_SCHEMA, tag="t")
    call = client.messages.calls[0]
    assert call["model"] == model and call["max_tokens"] == en.CLAUDE_MAX_TOKENS
    assert call["output_config"]["effort"] == "medium"
    assert call["output_config"]["format"]["schema"] == en.strict_schema(srv.PROSE_SCHEMA)
    assert call["system"][0]["text"] == srv.PROSE_SYSTEM and call["messages"][0]["content"] == "USER TEXT"
    assert "thinking" not in call and "temperature" not in call  # Opus 5.5 refuses a thinking budget


def test_v1_review_runs_on_the_claude_backend_with_the_v1_prompt(tmp_path):
    client = fake_client([V1_REPLY] * 30)
    eng = en.make_backend("claude", "claude-opus-5-5", sr.ReviewConfig(), api=api(tmp_path), client=client)
    state = sr.run_review(FIX / "seeded", tmp_path / "out", eng)
    assert state["run_metadata"].classifier_name == "anthropic:claude-opus-5-5"
    assert client.messages.calls and all(c["messages"][0]["content"].startswith(sr.PROMPT_HEADER)
                                         for c in client.messages.calls)


# ---- prices and the spend cap ---------------------------------------------------------------

def test_prices_match_the_published_list_checked_on_the_recorded_date():
    assert en.PRICES_CHECKED_ON == "2026-12-03"
    assert en.PRICES_PER_MTOK["claude-opus-5-5"] == {"input": 4.00, "output": 20.00, "cache_write": 5.00, "cache_read": 0.20}
    assert en.PRICES_PER_MTOK["claude-sonnet-5-5"]["input"] == 2.00 and en.PRICES_PER_MTOK["claude-sonnet-5-5"]["output"] == 10.00
    assert en.PRICES_PER_MTOK["claude-haiku-5-5"]["input"] == 0.10 and en.PRICES_PER_MTOK["claude-haiku-5-5"]["output"] == 0.50
    usage = SimpleNamespace(input_tokens=1000, cache_creation_input_tokens=600, cache_read_input_tokens=400, output_tokens=200)
    assert abs(en.cost_usd("claude-opus-5-5", usage) - (1000 * 4 + 600 * 5 + 400 * 0.2 + 200 * 20) / 1e6) < 1e-12


def test_the_run_cap_is_thirty_dollars_in_its_own_ledger():
    cfg = en.load_api_config()
    assert cfg.spend_cap_usd == 30.0
    guard = en.run_guard(cfg)
    assert guard.cap == 30.0 and guard.ledger != en.LEDGER  # the v2 ledger and its $50 budget stay separate
    assert guard.ledger == ROOT / "benchmarks" / "public" / "spend_ledger.jsonl"


def test_api_config_rejects_unknown_fields_and_unpriced_models(tmp_path):
    bad = tmp_path / "api.json"
    bad.write_text(json.dumps({"spend_cap": 5}), encoding="utf-8")
    with pytest.raises(Exception):
        en.load_api_config(bad)
    bad.write_text(json.dumps({"claude_model": "claude-unknown-1"}), encoding="utf-8")
    with pytest.raises(ValueError, match="no recorded price"):
        en.load_api_config(bad)
    assert en.load_api_config(tmp_path / "missing.json") == en.ApiConfig()


def test_a_call_that_could_cross_the_cap_is_refused_before_it_is_sent(tmp_path):
    client = fake_client()
    eng = en.make_backend("claude", "claude-opus-5-5", sr.ReviewConfig(), api=api(tmp_path, spend_cap_usd=0.10), client=client)
    with pytest.raises(en.BudgetExceeded, match="hard stop"):
        eng.generate("S", "U", srv.PROSE_SCHEMA)  # worst case 8000 output tokens at $20/M = $0.16
    assert client.messages.calls == [] and eng.guard.spent() == 0


def test_spend_accumulates_across_runs_and_prints_a_running_total(tmp_path):
    a = api(tmp_path, spend_cap_usd=5.0)
    for _ in range(2):  # two separate engines, as two submittals in two runs
        eng = en.make_backend("claude", "claude-sonnet-5-5", sr.ReviewConfig(), api=a, client=fake_client())
        eng.generate("S", "U", srv.PROSE_SCHEMA, tag="x")
    one = (1000 * 2 + 600 * 2.5 + 400 * 0.1 + 200 * 10) / 1e6
    assert abs(eng.guard.spent() - 2 * one) < 1e-9
    assert en.spend_line(eng) == f"[spend] ${2 * one:.4f} of the $5.00 cap spent so far (ledger.jsonl)"
    assert en.spend_line(en.make_backend("ollama", "gemma3:4b", sr.ReviewConfig())) == ""


# ---- the API key ----------------------------------------------------------------------------

def test_without_the_key_the_cli_stops_and_says_how_to_set_it(tmp_path, capsys):
    code = sr.main(["--input", str(FIX / "seeded"), "--output", str(tmp_path / "o"), "--backend", "claude",
                    "--model", "claude-haiku-5-5"])
    out = capsys.readouterr().out
    assert code == 1 and "ANTHROPIC_API_KEY is not set" in out and "setx ANTHROPIC_API_KEY" in out
    assert "[N7" not in out  # stopped before any model step


def test_the_key_is_read_only_from_the_environment_and_never_written(tmp_path, monkeypatch):
    sentinel = "TEST-SENTINEL-NOT-A-REAL-KEY-4417"
    monkeypatch.setenv("ANTHROPIC_API_KEY", sentinel)
    eng = en.make_backend("claude", "claude-haiku-5-5", sr.ReviewConfig(), api=api(tmp_path), client=fake_client([V1_REPLY] * 30))
    sr.run_review(FIX / "seeded", tmp_path / "out", eng)
    for p in tmp_path.rglob("*"):
        if p.is_file():
            assert sentinel not in p.read_text(encoding="utf-8", errors="replace")
    for name in ("engines.py", "api_config.json", "tools/run_public_bench.py"):
        src = (ROOT / name).read_text(encoding="utf-8")
        assert "sk-ant-" not in src and "print(os.environ" not in src and "ANTHROPIC_API_KEY\"]" not in src


def test_the_claude_backend_refuses_a_package_that_is_not_a_frozen_public_set(tmp_path, capsys):
    import shutil
    pkg = tmp_path / "mine"
    shutil.copytree(FIX / "seeded", pkg)
    (pkg / "sequence.txt").write_text("SEQ: edited\n", encoding="utf-8")
    assert sr.main(["--input", str(pkg), "--output", str(tmp_path / "o"), "--backend", "claude"]) == 1
    assert "stays on this machine" in capsys.readouterr().out


# ---- per-backend correction gate --------------------------------------------------------------

@pytest.fixture
def env(tmp_path):
    lib = tmp_path / "library.json"
    lib.write_text(json.dumps({"library_version": "1.0.0", "rules": []}), encoding="utf-8")

    def run(command, *args, client=None):
        base = ["--jobs-dir", str(tmp_path / "jobs"), "--cases-dir", str(tmp_path / "cases"), "--library", str(lib),
                "--scorecards-dir", str(tmp_path / "cards"), "--runs-dir", str(tmp_path / "runs"),
                "--registry", str(tmp_path / "registry.json"), "--results-dir", str(tmp_path / "results")]
        return cli.main([command, *base, *args], client=client)
    run.cases, run.cards = tmp_path / "cases", tmp_path / "cards"
    return run


def test_each_backend_keeps_its_own_baseline_and_gate(env, capsys):
    claude = ["--backend", "claude", "--model", "claude-haiku-5-5"]
    key = "claude-claude-haiku-5-5"
    assert env("eval", "--accept", *claude, client=OracleClient()) == 0
    assert (env.cards / "backends" / key / "baseline.json").is_file()
    assert not (env.cards / "baseline.json").exists()  # the default backend's baseline is untouched
    card = json.loads((env.cards / "backends" / key / "baseline.json").read_text(encoding="utf-8"))
    assert card["backend"] == key

    assert env("gate", client=OracleClient()) == 1  # the default backend has no baseline of its own yet
    assert "no saved baseline scorecard for this backend" in capsys.readouterr().out

    assert env("gate", *claude, client=OracleClient()) == 0
    report = case_gate.latest_report(env.cases, key)
    assert json.loads(report.read_text(encoding="utf-8"))["fingerprint"]["backend"] == key
    assert env("accept", *claude, "--reason", "first claude baseline", "--reviewer", "Reviewer One") == 0
    assert case_gate.load_baseline(env.cases, key) and case_gate.load_baseline(env.cases) is None

    # a change that breaks this backend fails its gate, and its report can never be accepted
    assert env("gate", *claude, client=OracleClient(everything_is_an_error=True)) == 1
    with pytest.raises(SystemExit, match="gate FAIL"):
        env("accept", *claude)
    # a report made on one backend is never accepted as another backend's baseline
    assert env("eval", "--accept", client=OracleClient()) == 0
    with pytest.raises(SystemExit, match="Each backend accepts only its own gate reports"):
        env("accept", "--report", str(report))


def test_a_scorecard_from_another_backend_is_not_a_baseline():
    from improve import scorecard
    card = {"sets": ["a"], "backend": "claude-claude-opus-5-5", "totals": {}}
    base = {"sets": ["a"], "totals": {}}
    assert "each backend keeps its own baseline" in scorecard.compare(card, base)[0]
