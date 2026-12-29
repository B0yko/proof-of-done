"""Checks for destructive aliases, invalid CI gates and ambiguous agent traces."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from proof_of_done import audit, cli, traces
from proof_of_done.transcript import agent_trace


@pytest.fixture
def transcript(tmp_path: Path) -> Path:
    path = tmp_path / "session.jsonl"
    path.write_bytes(Path(audit.demo_files()[0]).read_bytes())
    return path


@pytest.mark.parametrize("rate", ["nan", "inf", "1.01", "-0.01"])
def test_invalid_ci_threshold(rate: str, tmp_path: Path) -> None:
    report = tmp_path / "report"
    assert (
        cli.main(["audit", "--demo", "--ci", "--max-unsupported-rate", rate, "--out", str(report)])
        == 2
    )
    assert not report.exists()


@pytest.mark.parametrize("flag", ["--out", "--export-traces"])
@pytest.mark.parametrize("alias", ["same", "hard", "soft", "subagent"])
def test_output_cannot_overwrite_input(transcript: Path, flag: str, alias: str) -> None:
    target = transcript
    if alias == "subagent":
        target = transcript.parent / "session/subagents/agent-child.jsonl"
        target.parent.mkdir(parents=True)
        target.write_bytes(transcript.read_bytes())
    if alias in {"hard", "soft"}:
        target = transcript.with_suffix(".alias")
        if alias == "soft":
            target.symlink_to(transcript)
        else:
            os.link(transcript, target)
    before = target.read_bytes()
    assert cli.main(["audit", str(transcript), flag, str(target)]) == 2
    assert target.read_bytes() == before


def test_output_aliases_and_ci_summary(transcript: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = str(transcript.with_suffix(".txt"))
    assert cli.main(["audit", str(transcript), "--out", out, "--export-traces", out]) == 2
    assert not Path(out).exists()
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(transcript))
    assert cli.main(["audit", str(transcript), "--ci"]) == 2


def test_unreadable_input_preserves_previous_export(tmp_path: Path) -> None:
    out = tmp_path / "trace"
    out.write_bytes(b"previous")
    bad = tmp_path / "bad"
    bad.write_bytes(b"broken")
    assert cli.main(["audit", str(bad), "--export-traces", str(out)]) == 3
    assert out.read_bytes() == b"previous"
    assert set(tmp_path.iterdir()) == {out, bad}


def test_export_failure_is_atomic(transcript: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = transcript.with_suffix(".txt")
    out.write_bytes(b"previous")

    def fail(*args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(audit.TraceWriter, "write", fail)
    assert cli.main(["audit", str(transcript), "--export-traces", str(out)]) == 2
    assert out.read_bytes() == b"previous"
    assert set(out.parent.iterdir()) == {transcript, out}


@pytest.mark.parametrize(
    "bad",
    [
        b"  \n",
        b"\xff",
        b'{"a":0,"a":1}',
        b'{"x":NaN}',
        b'{"x":1e9999}',
        b"[" * 2000,
    ],
)
def test_bad_trace_has_json_diagnostics(
    bad: bytes, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trace = tmp_path / "trace"
    trace.write_bytes(bad)
    assert cli.main(["trace", "validate", str(trace), "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert not data["valid"] and data["schema"] == traces.SCHEMA_NAME
    assert data["errors"][0].startswith(f"{trace}:1:")
    assert not agent_trace.parse_traces(str(trace))


def test_redacted_export_and_roundtrip_counts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "private-config.yaml"
    config.write_text("version: 1\n", encoding="utf-8")
    export = tmp_path / "trace.jsonl"
    result = audit.run_audit(
        demo=True, export_traces_path=str(export), redact=True, config_path=str(config)
    )
    assert "private-config" not in result.report.config_description
    assert "private-config" not in export.read_text()
    assert not export.stat().st_mode & 0o077
    assert cli.main(["trace", "validate", str(export), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["valid"]
    replay = audit.run_audit(paths=[str(export)], source="agent-trace")
    assert replay.report.files_processed == 1
    assert replay.report.sessions > 1


def test_empty_session_is_not_a_passing_ci_run(tmp_path: Path) -> None:
    path = tmp_path / "empty.jsonl"
    path.touch()
    assert cli.main(["audit", str(path)]) == 0
    assert cli.main(["audit", str(path), "--ci"]) == 3


def test_ci_does_not_ignore_damaged_trace_rows(tmp_path: Path) -> None:
    path = tmp_path / "record.jsonl"
    audit.run_audit(demo=True, export_traces_path=str(path))
    with path.open("ab") as stream:
        stream.write(b'{"broken":')
    assert cli.main(["audit", str(path)]) == 0
    assert cli.main(["audit", str(path), "--ci", "--max-unsupported-rate", "1"]) == 3


def test_init_refuses_dangling_symlink(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    dest = tmp_path / "missing"
    (tmp_path / ".proof-of-done.yaml").symlink_to(dest)
    assert cli.main(["init", "--force"]) == 2
    assert not dest.exists()
