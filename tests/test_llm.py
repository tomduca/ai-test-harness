import pytest
from langchain_core.runnables import RunnableLambda

import ai_test_harness.llm as llm_module
from ai_test_harness.llm import LLMChainError, LLMConfigError, get_llm


def unavailable(_):
    raise RuntimeError("503 UNAVAILABLE")


@pytest.fixture(autouse=True)
def fresh_cache():
    get_llm.cache_clear()
    yield
    get_llm.cache_clear()


def test_missing_config_raises_a_clear_error(monkeypatch):
    monkeypatch.setenv("LLM_MODELS", "")  # empty counts as set: .env won't override it
    with pytest.raises(LLMConfigError, match="LLM_MODELS"):
        get_llm()


def test_entries_must_include_a_provider(monkeypatch):
    monkeypatch.setenv("LLM_MODELS", "gemini-3.8-flash")
    with pytest.raises(LLMConfigError, match="provider:model"):
        get_llm()


def test_falls_back_and_remembers_which_model_answered(monkeypatch):
    def fake_build(spec):
        if spec == "fake:down":
            return RunnableLambda(unavailable)
        return RunnableLambda(lambda _: f"answered by {spec}")

    monkeypatch.setattr(llm_module, "_build", fake_build)
    monkeypatch.setenv("LLM_MODELS", "fake:down,fake:up")

    chain = get_llm()
    assert chain.invoke("hi") == "answered by fake:up"
    assert chain.last_model == "fake:up"


def test_reports_every_failure_when_all_models_fail(monkeypatch):
    monkeypatch.setattr(llm_module, "_build", lambda spec: RunnableLambda(unavailable))
    monkeypatch.setenv("LLM_MODELS", "fake:a,fake:b")

    with pytest.raises(LLMChainError) as info:
        get_llm().invoke("hi")
    assert "fake:a" in str(info.value)
    assert "fake:b" in str(info.value)


def test_daily_quota_exhaustion_is_recognised(monkeypatch):
    def out_of_daily_quota(_):
        raise RuntimeError(
            "429 Rate limit reached ... on tokens per day (TPD): Limit 200000"
        )

    monkeypatch.setattr(
        llm_module, "_build", lambda spec: RunnableLambda(out_of_daily_quota)
    )
    monkeypatch.setenv("LLM_MODELS", "fake:a,fake:b")
    with pytest.raises(LLMChainError) as info:
        get_llm().invoke("hi")
    assert info.value.daily_quota_exhausted
    assert "[daily_quota] fake:a" in str(info.value)


def test_a_transient_failure_is_not_daily_exhaustion(monkeypatch):
    def fake_build(spec):
        if spec == "fake:a":
            return RunnableLambda(
                lambda _: (_ for _ in ()).throw(RuntimeError("tokens per day"))
            )
        return RunnableLambda(unavailable)  # 503: may recover in a minute

    monkeypatch.setattr(llm_module, "_build", fake_build)
    monkeypatch.setenv("LLM_MODELS", "fake:a,fake:b")
    with pytest.raises(LLMChainError) as info:
        get_llm().invoke("hi")
    assert not info.value.daily_quota_exhausted


def test_long_errors_keep_their_cause(monkeypatch):
    def long_failure(_):
        raise RuntimeError(
            "Failed to parse TestPlan from completion " + "x" * 2000 + " REAL CAUSE"
        )

    monkeypatch.setattr(llm_module, "_build", lambda spec: RunnableLambda(long_failure))
    monkeypatch.setenv("LLM_MODELS", "fake:a")
    with pytest.raises(LLMChainError) as info:
        get_llm().invoke("hi")
    assert "Failed to parse" in str(info.value)  # the head says what failed
    assert "REAL CAUSE" in str(info.value)  # the tail says why
