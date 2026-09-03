"""Verdict result-type behavior: the referee's PASS/WARN/FAIL/SKIP collector."""

from pypsa_app.backend.referee.verdict import Finding, Verdict


def test_ok_warn_fail_skip_append_findings() -> None:
    verdict = Verdict(checker="demo")
    verdict.ok("code-1", "all good")
    verdict.warn("code-2", "hm")
    verdict.fail("code-3", "broken")
    verdict.skip("code-4", "not applicable")

    assert verdict.findings == [
        Finding(level="pass", code="code-1", msg="all good"),
        Finding(level="warn", code="code-2", msg="hm"),
        Finding(level="fail", code="code-3", msg="broken"),
        Finding(level="skip", code="code-4", msg="not applicable"),
    ]


def test_failed_true_iff_any_fail_finding() -> None:
    clean = Verdict(checker="demo")
    clean.ok("code-1", "fine")
    clean.warn("code-2", "meh")
    assert clean.failed is False

    broken = Verdict(checker="demo")
    broken.ok("code-1", "fine")
    broken.fail("code-2", "nope")
    assert broken.failed is True


def test_merge_keeps_self_checker_and_combines_findings() -> None:
    a = Verdict(checker="a")
    a.ok("a-1", "fine")
    b = Verdict(checker="b")
    b.fail("b-1", "broken")

    a.merge(b)

    assert a.checker == "a"
    assert a.failed is True
    assert [f.code for f in a.findings] == ["a-1", "b-1"]


def test_fail_lines_renders_fail_findings_and_summary() -> None:
    verdict = Verdict(checker="bundle")
    verdict.ok("ok-1", "fine")
    verdict.warn("warn-1", "meh")
    verdict.fail("fail-1", "first problem")
    verdict.fail("fail-2", "second problem")
    verdict.skip("skip-1", "not applicable")

    rendered = verdict.fail_lines()
    lines = rendered.splitlines()

    assert lines[0] == "[FAIL] fail-1: first problem"
    assert lines[1] == "[FAIL] fail-2: second problem"
    assert lines[2] == "-- bundle: 1 pass, 1 warn, 2 fail, 1 skip"


def test_fail_lines_summary_only_when_no_fails() -> None:
    verdict = Verdict(checker="bundle")
    verdict.ok("ok-1", "fine")

    assert verdict.fail_lines() == "-- bundle: 1 pass, 0 warn, 0 fail, 0 skip"
