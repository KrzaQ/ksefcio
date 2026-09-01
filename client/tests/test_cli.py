"""The CLI's contract with programs that call it.

Two things here are load-bearing for callers and invisible to a human trying it
by hand: stdout carries JSON and nothing else, and exit codes distinguish
failures. A caller that has to grep an error message to tell "the agent is not
running" from "the invoice was rejected" cannot behave sensibly, which is the
whole reason the codes exist.
"""

import json

import httpx
import pytest

from ksefcio_client import cli
from ksefcio_client.agent_client import AgentError
from ksefcio_client.ksef_backend import BackendError


class Args:
    """Stand-in for the parsed namespace, for _read_structured."""

    def __init__(self, **kw):
        self.json = kw.get("json")
        self.json_file = kw.get("json_file")


class TestStructuredInput:
    def test_reads_a_json_string(self):
        assert cli._read_structured(Args(json='{"a": 1}')) == {"a": 1}

    def test_reads_a_file(self, tmp_path):
        f = tmp_path / "in.json"
        f.write_text('{"a": 2}')
        assert cli._read_structured(Args(json_file=str(f))) == {"a": 2}

    def test_reads_stdin_only_when_asked(self, monkeypatch):
        """Detecting stdin by isatty() hangs forever whenever the caller is not a
        terminal and piped nothing — which is most programmatic invocations."""
        import io
        monkeypatch.setattr("sys.stdin", io.StringIO('{"a": 3}'))
        assert cli._read_structured(Args(json_file="-")) == {"a": 3}

    def test_no_input_is_not_an_error(self, monkeypatch):
        # Notably: does not touch stdin at all.
        monkeypatch.setattr("sys.stdin", None)
        assert cli._read_structured(Args()) == {}

    def test_rejects_malformed_json(self):
        with pytest.raises(ValueError, match="not valid JSON"):
            cli._read_structured(Args(json="{nope"))

    def test_rejects_a_non_object(self):
        with pytest.raises(ValueError, match="must be a JSON object"):
            cli._read_structured(Args(json="[1, 2]"))


def run_with_failure(monkeypatch, capsys, exc, argv=None):
    """Run main() with a connection that fails in a given way."""
    async def boom(_args):
        raise exc

    monkeypatch.setattr(cli, "_connect", boom)
    code = cli.main(argv or ["--backend", "http://x", "list-entities"])
    out, err = capsys.readouterr()
    return code, out, err


class TestExitCodes:
    def test_a_missing_agent_has_its_own_code(self, monkeypatch, capsys):
        """The one condition a caller can act on, and the one it cannot
        recognise reliably from error text."""
        code, out, _ = run_with_failure(
            monkeypatch, capsys, AgentError("agent_unreachable", "no socket"))
        assert code == cli.EXIT_AGENT_UNREACHABLE
        assert json.loads(out)["error"] == "agent_unreachable"

    def test_other_agent_errors_are_not_mistaken_for_a_missing_agent(self, monkeypatch, capsys):
        code, out, _ = run_with_failure(
            monkeypatch, capsys, AgentError("decrypt_failed", "bad blob"))
        assert code == cli.EXIT_ERROR
        assert json.loads(out)["error"] == "decrypt_failed"

    def test_a_backend_http_error(self, monkeypatch, capsys):
        code, out, _ = run_with_failure(monkeypatch, capsys, BackendError(500, "boom"))
        assert code == cli.EXIT_BACKEND
        assert json.loads(out)["error"] == "backend_error"

    def test_an_unreachable_backend_is_a_backend_failure_not_a_bug(self, monkeypatch, capsys):
        """A refused connection is httpx's, not ours; without this it surfaced as
        an internal error and looked like a defect in the CLI."""
        code, out, _ = run_with_failure(
            monkeypatch, capsys, httpx.ConnectError("refused"))
        assert code == cli.EXIT_BACKEND
        assert json.loads(out)["error"] == "backend_unreachable"

    def test_invalid_input(self, monkeypatch, capsys):
        code, out, _ = run_with_failure(monkeypatch, capsys, ValueError("unknown NIP"))
        assert code == cli.EXIT_INVALID
        assert json.loads(out)["error"] == "invalid_input"

    def test_anything_else_is_a_generic_error(self, monkeypatch, capsys):
        code, out, _ = run_with_failure(monkeypatch, capsys, RuntimeError("surprise"))
        assert code == cli.EXIT_ERROR
        assert json.loads(out)["error"] == "internal_error"

    def test_usage_errors_exit_2(self, capsys):
        with pytest.raises(SystemExit) as exc:
            cli.main(["--backend", "http://x", "no-such-command"])
        assert exc.value.code == cli.EXIT_USAGE


class TestOutputContract:
    def test_success_is_json_on_stdout(self, capsys):
        cli._emit({"hello": "world"})
        out, err = capsys.readouterr()
        assert json.loads(out) == {"ok": True, "result": {"hello": "world"}}
        assert err == ""

    def test_failures_are_json_on_stdout_and_prose_on_stderr(self, capsys):
        cli._fail(cli.EXIT_INVALID, "invalid_input", "bad NIP")
        out, err = capsys.readouterr()
        # Parseable by the caller...
        assert json.loads(out) == {"ok": False, "error": "invalid_input", "message": "bad NIP"}
        # ...and legible to a human, without polluting the parseable stream.
        assert "bad NIP" in err

    def test_non_ascii_survives(self, capsys):
        cli._emit({"name": "Marek Wiśniewski", "method": "gotówka"})
        out, _ = capsys.readouterr()
        assert json.loads(out)["result"]["name"] == "Marek Wiśniewski"


class TestParser:
    def test_every_documented_subcommand_parses(self):
        parser = cli.build_parser()
        for argv in (
            ["list-entities"],
            ["list-invoices", "9910439312", "--role", "seller"],
            ["get-invoice", "9910439312", "REF-1"],
            ["unpaid-summary"],
            ["list-invoice-series", "9910439312"],
            ["next-invoice-number", "9910439312", "PZ-{n}/{yyyy}"],
            ["list-drafts", "9910439312"],
            ["delete-draft", "9910439312", "abc"],
            ["create-draft", "9910439312", "--xml-file", "x.xml"],
            ["create-invoice", "9910439312"],
        ):
            assert parser.parse_args(["--backend", "http://x", *argv]).command == argv[0]

    def test_backend_is_required(self):
        with pytest.raises(SystemExit):
            cli.build_parser().parse_args(["list-entities"])
