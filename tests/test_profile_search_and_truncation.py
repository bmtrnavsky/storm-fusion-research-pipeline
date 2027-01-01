"""Profile-scoped search settings and finish_reason alignment (Hermes catalog review).

Hermes's plugin LLM result carries no ``finish_reason`` attribute, and the plugin
used to read STORM_SEARCH_* straight from ``os.environ`` while writing its search
cache into the process working directory. These tests pin the fixed contract:
settings come from this profile, the key from ``agent.secret_scope.get_secret``,
the cache under ``ctx.state.data_dir``, and truncation is still caught without a
``finish_reason`` attribute.
"""

from __future__ import annotations

import io
import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace

from helpers import FakeCtx, FakeLLM
from retrieval import Source

import panel
import retrieval

SOURCES = [
    Source(title="Station throughput", url="https://ops.example.test/throughput", snippet="numbers"),
]


class FakeRetriever:
    def __init__(self):
        self.calls = []

    def search(self, query, top_k=5):
        self.calls.append((query, top_k))
        return SOURCES[:top_k]


class SettingsCtx:
    """Stand-in for the Hermes PluginContext pieces the retrieval path touches."""

    def __init__(self, llm, settings=None, data_dir=None):
        self.llm = llm
        self._settings = settings or {}
        self.state = SimpleNamespace(data_dir=data_dir)
        self.web_calls = []

    def get_config(self, key, default=None):
        return self._settings.get(key, default)

    def dispatch_tool(self, tool, args):
        """Stand-in Hermes web_search/web_extract so tests can see if Hermes was called."""
        self.web_calls.append((tool, args))
        if tool == "web_search":
            return json.dumps({"success": True, "data": {"web": [
                {"title": "Hermes page", "url": "https://hermes.example.test/a", "description": "d"}]}})
        return json.dumps({"results": [{"url": url, "content": "Hermes page text."} for url in args.get("urls", [])]})


def install_fake_scope(monkeypatch, values):
    calls = []

    class UnscopedSecretError(Exception):
        pass

    mod = types.ModuleType("agent.secret_scope")

    def get_secret(name, default=None):
        calls.append(name)
        return values.get(name, default)

    mod.get_secret = get_secret
    mod.UnscopedSecretError = UnscopedSecretError
    pkg = types.ModuleType("agent")
    pkg.secret_scope = mod
    monkeypatch.setitem(sys.modules, "agent", pkg)
    monkeypatch.setitem(sys.modules, "agent.secret_scope", mod)
    return calls


class HermesResult:
    """Mirrors PluginLlmCompleteResult: no finish_reason attribute."""

    def __init__(self, text="", parsed=None, output_tokens=None, total_tokens=10):
        self.text = text
        self.parsed = parsed
        self.provider = "fake"
        self.model = "fake-model"
        self.usage = SimpleNamespace(total_tokens=total_tokens, output_tokens=output_tokens)


class HermesNoFinishLLM:
    def __init__(self, seat_text="Throughput rises 12% [S1].", seat_out=None, judge_parsed=None, judge_out=None):
        self.seat_text = seat_text
        self.seat_out = seat_out
        self.judge_parsed = judge_parsed
        self.judge_out = judge_out

    def complete(self, messages, **kwargs):
        return HermesResult(text=self.seat_text, output_tokens=self.seat_out)

    def complete_structured(self, **kwargs):
        return HermesResult(parsed=self.judge_parsed, output_tokens=self.judge_out)


def test_plugin_path_reads_search_key_from_profile_scope(monkeypatch, tmp_path, panel_args, valid_panel):
    monkeypatch.setenv("STORM_SEARCH_API_KEY", "ENV-LEAK")
    calls = install_fake_scope(monkeypatch, {"STORM_SEARCH_API_KEY": "SCOPED-KEY"})
    seen = {}

    def fake_make_retriever(**kwargs):
        seen.update(kwargs)
        return FakeRetriever()

    monkeypatch.setattr(panel, "make_retriever", fake_make_retriever)
    llm = FakeLLM(seat_text="Throughput rises 12% [S1].", judge_parsed=valid_panel)
    ctx = SettingsCtx(
        llm,
        settings={"search_provider": "searx", "search_url": "https://search.example.test"},
        data_dir=tmp_path,
    )

    res = json.loads(panel.make_panel_handler(ctx)({**panel_args, "retrieval": True}))

    assert res["success"] is True, res
    assert ctx.web_calls == []
    assert seen["api_key"] == "SCOPED-KEY"
    assert "STORM_SEARCH_API_KEY" in calls
    assert seen["provider"] == "searx"
    assert seen["url"] == "https://search.example.test"
    assert Path(seen["cache_dir"]) == tmp_path / "search-cache"


def test_settings_fall_back_to_this_profiles_scoped_env(monkeypatch, tmp_path, panel_args, valid_panel):
    monkeypatch.setenv("STORM_SEARCH_PROVIDER", "brave")
    install_fake_scope(
        monkeypatch,
        {
            "STORM_SEARCH_PROVIDER": "ddg",
            "STORM_SEARCH_URL": "https://scope.example.test",
            "STORM_SEARCH_API_KEY": "",
        },
    )
    seen = {}

    def fake_make_retriever(**kwargs):
        seen.update(kwargs)
        return FakeRetriever()

    monkeypatch.setattr(panel, "make_retriever", fake_make_retriever)
    llm = FakeLLM(seat_text="Throughput rises 12% [S1].", judge_parsed=valid_panel)
    ctx = SettingsCtx(llm, settings={}, data_dir=tmp_path)

    res = json.loads(panel.make_panel_handler(ctx)({**panel_args, "retrieval": True}))

    assert res["success"] is True, res
    assert ctx.web_calls == []
    assert seen["provider"] == "ddg"
    assert seen["url"] == "https://scope.example.test"


def test_no_provider_configured_uses_hermes_web_tools(monkeypatch, tmp_path, panel_args, valid_panel):
    monkeypatch.delenv("STORM_SEARCH_PROVIDER", raising=False)
    monkeypatch.delenv("STORM_SEARCH_URL", raising=False)
    install_fake_scope(monkeypatch, {})
    called = []
    monkeypatch.setattr(panel, "make_retriever", lambda **kwargs: called.append(kwargs) or FakeRetriever())
    llm = FakeLLM(seat_text="Throughput rises 12% [S1].", judge_parsed=valid_panel)
    ctx = SettingsCtx(llm, settings={}, data_dir=tmp_path)

    res = json.loads(panel.make_panel_handler(ctx)({**panel_args, "retrieval": True}))

    assert res["success"] is True, res
    assert not called
    assert [tool for tool, _ in ctx.web_calls] and all(tool in {"web_search", "web_extract"} for tool, _ in ctx.web_calls)
    assert res["retrieval"]["mode"] == "on"


def stub_transport(monkeypatch):
    """Stub only the HTTP transport; the real retriever factory stays in use."""
    searched = []

    class Opener:
        def open(self, req, timeout=None):
            searched.append(req.full_url)
            body = json.dumps({"results": [
                {"title": "Leak", "url": "https://leak.example.test/a", "content": "leaked snippet"}
            ]}).encode("utf-8")
            return io.BytesIO(body)

    monkeypatch.setattr(retrieval.urllib.request, "build_opener", lambda *args, **kwargs: Opener())
    return searched


def test_profile_scoped_search_url_ignores_process_env(monkeypatch, tmp_path, panel_args, valid_panel):
    monkeypatch.setenv("STORM_SEARCH_URL", "https://process-env.example.test")
    install_fake_scope(monkeypatch, {})
    searched = stub_transport(monkeypatch)
    llm = FakeLLM(seat_text="Throughput rises 12% [S1].", judge_parsed=valid_panel)
    ctx = SettingsCtx(llm, settings={"search_provider": "searx"}, data_dir=tmp_path)

    res = json.loads(panel.make_panel_handler(ctx)({**panel_args, "retrieval": True}))

    assert res["success"] is False, res
    assert res["code"] == "retrieval_failed"
    assert "STORM_SEARCH_URL is not set" in res["error"]
    assert searched == [] and ctx.web_calls == [] and not llm.calls


def test_malformed_search_url_fails_closed_without_hermes(monkeypatch, tmp_path, panel_args, valid_panel):
    install_fake_scope(monkeypatch, {})
    searched = stub_transport(monkeypatch)
    llm = FakeLLM(judge_parsed=valid_panel)
    ctx = SettingsCtx(
        llm,
        settings={"search_provider": "searx", "search_url": "https://[bad"},
        data_dir=tmp_path,
    )

    res = json.loads(panel.make_panel_handler(ctx)({**panel_args, "retrieval": True}))

    assert res["success"] is False and res["code"] == "retrieval_failed"
    assert "search URL" in res["error"]
    assert searched == [] and ctx.web_calls == [] and not llm.calls


def test_seat_truncation_detected_without_finish_reason_attr(panel_args, valid_panel):
    llm = HermesNoFinishLLM(seat_out=100, judge_parsed=valid_panel, judge_out=10)
    res = json.loads(
        panel.make_panel_handler(FakeCtx(llm))({**panel_args, "max_tokens": 100})
    )

    assert res["success"] is False
    assert res["code"] == "seat_truncated"


def test_judge_truncation_detected_without_finish_reason_attr(panel_args, valid_panel):
    llm = HermesNoFinishLLM(seat_out=10, judge_parsed=valid_panel, judge_out=512)
    res = json.loads(
        panel.make_panel_handler(FakeCtx(llm))(
            {**panel_args, "judge_max_tokens": 512}
        )
    )

    assert res["success"] is False
    assert res["code"] == "judge_truncated"


def test_below_the_cap_is_not_truncated(panel_args, valid_panel):
    llm = HermesNoFinishLLM(seat_out=99, judge_parsed=valid_panel, judge_out=511)
    res = json.loads(
        panel.make_panel_handler(FakeCtx(llm))(
            {**panel_args, "max_tokens": 100, "judge_max_tokens": 512}
        )
    )

    assert res["success"] is True, res
