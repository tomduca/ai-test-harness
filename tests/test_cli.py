import pytest

from ai_test_harness.cli import main


@pytest.fixture(autouse=True)
def no_default_target(monkeypatch):
    monkeypatch.delenv("HARNESS_TARGET", raising=False)


def test_targets_are_listed(capsys):
    assert main(["targets"]) == 0
    assert "lu2met" in capsys.readouterr().out


def test_scenarios_are_listed_without_any_llm(capsys):
    assert main(["scenarios", "--target", "lu2met"]) == 0
    out = capsys.readouterr().out
    assert "navigation::the-main-menu-offers-exactly-the-expected-items" in out
    assert "qso_lookup::the-log-data-is-kept-up-to-date" in out


def test_an_unknown_target_is_a_usage_error(capsys):
    assert main(["run", "--target", "nope"]) == 2
    assert "unknown target 'nope'" in capsys.readouterr().err


from ai_test_harness import cli
from ai_test_harness.preflight import PreflightResult


def _probe(ok: bool, seen: list[str]):
    def check_target(url):
        seen.append(url)
        return PreflightResult(url, ok, "HTTP 200" if ok else "URLError: refused", 3)

    return check_target


def _must_not_run(*args, **kwargs):
    raise AssertionError("scenarios ran against an unreachable target")


def test_an_unreachable_target_stops_the_run_with_exit_code_3(
    monkeypatch, capsys, tmp_path
):
    seen = []
    monkeypatch.setattr(cli, "check_target", _probe(False, seen))
    monkeypatch.setattr(cli, "run_specs", _must_not_run)
    monkeypatch.delenv("BASE_URL", raising=False)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    assert cli.main(["run", "--target", "lu2met"]) == 3
    assert seen == ["https://www.lu2met.ar/api/health"]
    assert "target unreachable" in capsys.readouterr().err
    assert "Target unreachable" in summary.read_text()


def test_a_reachable_target_runs_the_scenarios(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "check_target", _probe(True, seen))
    monkeypatch.setattr(cli, "run_specs", lambda target, only=None, record=False: [])
    monkeypatch.setattr(cli, "write_github_summary", lambda finals, title: None)
    monkeypatch.setenv("BASE_URL", "http://localhost:8000")

    assert cli.main(["run", "--target", "lu2met"]) == 0
    assert seen == [
        "http://localhost:8000/api/health"
    ]  # BASE_URL is probed, not production


def test_skip_preflight_does_not_probe(monkeypatch):
    monkeypatch.setattr(cli, "check_target", _must_not_run)
    monkeypatch.setattr(cli, "run_specs", lambda target, only=None, record=False: [])
    monkeypatch.setattr(cli, "write_github_summary", lambda finals, title: None)

    assert cli.main(["run", "--target", "lu2met", "--skip-preflight"]) == 0


def test_a_filter_that_matches_nothing_is_a_usage_error(monkeypatch, capsys):
    monkeypatch.setattr(cli, "check_target", _must_not_run)
    monkeypatch.setattr(cli, "run_specs", _must_not_run)

    assert cli.main(["run", "--target", "lu2met", "--only", "no-such-scenario"]) == 2
    assert "no scenarios match --only 'no-such-scenario'" in capsys.readouterr().err


def test_a_filter_that_matches_is_passed_to_the_run(monkeypatch):
    seen = []

    def fake_run_specs(target, only=None, record=False):
        seen.append(only)
        return []

    monkeypatch.setattr(cli, "run_specs", fake_run_specs)
    monkeypatch.setattr(cli, "write_github_summary", lambda finals, title: None)

    args = [
        "run",
        "--target",
        "lu2met",
        "--only",
        "kept-up-to-date",
        "--skip-preflight",
    ]
    assert cli.main(args) == 0
    assert seen == ["kept-up-to-date"]
