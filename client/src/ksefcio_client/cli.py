"""ksefcio command line — the same tools the MCP shim exposes, for programs.

The shim speaks JSON-RPC over stdio and its responses are written for a model to
read. A program wanting to file a draft should not have to pretend to be one, nor
reimplement the agent socket protocol, the crypto and the FA(3) builder to avoid
it. So this is a third entry point over the identical `tools.py` functions.

Contract, because callers depend on it:

- **stdout carries JSON and nothing else.** Diagnostics go to stderr, so a caller
  can pipe stdout straight into a parser.
- **exit codes distinguish failures.** In particular a missing agent has its own
  code: it is the one condition a caller can act on ("start ksefcio-agent") and
  the one it cannot reliably recognise from error text.
- structured arguments arrive as JSON — `--json`, `--json-file` or stdin —
  rather than being assembled from flags.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import logging
import sys
from pathlib import Path
from typing import Any

import httpx

from ksefcio_client import normalize, socket_path, tools
from ksefcio_client.agent_client import AgentClient, AgentError
from ksefcio_client.ksef_backend import BackendError, KsefcioBackend

log = logging.getLogger("ksefcio.cli")

# Exit codes. Stable — callers branch on these.
EXIT_OK = 0
EXIT_USAGE = 2
EXIT_AGENT_UNREACHABLE = 3
EXIT_BACKEND = 4
EXIT_INVALID = 5
EXIT_ERROR = 1


def _fail(code: int, error: str, message: str) -> int:
    """Report a failure as JSON on stdout as well as a code.

    Both, deliberately: the code is what a caller branches on, the JSON is what
    it shows a human. Making it parse the message to tell cases apart is exactly
    what the codes exist to avoid.
    """
    json.dump({"ok": False, "error": error, "message": message}, sys.stdout)
    sys.stdout.write("\n")
    print(f"ksefcio: {message}", file=sys.stderr)
    return code


def _emit(payload: Any) -> int:
    json.dump({"ok": True, "result": payload}, sys.stdout, ensure_ascii=False, default=str)
    sys.stdout.write("\n")
    return EXIT_OK


def _read_structured(args: argparse.Namespace) -> dict[str, Any]:
    """Structured input from --json, or --json-file (with '-' meaning stdin).

    Reading stdin is deliberately opt-in. Detecting it by isatty() looks
    convenient and hangs forever the moment the caller is not a terminal and did
    not pipe anything — which is every programmatic invocation that happens not
    to need a payload.
    """
    raw: str | None = None
    if args.json:
        raw = args.json
    elif args.json_file == "-":
        raw = sys.stdin.read().strip() or None
    elif args.json_file:
        raw = Path(args.json_file).read_text()

    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"input is not valid JSON: {e}")
    if not isinstance(parsed, dict):
        raise ValueError("input must be a JSON object")
    return parsed


async def _connect(args: argparse.Namespace) -> tuple[AgentClient, KsefcioBackend, tools.ShimState]:
    sock = Path(args.socket) if args.socket else socket_path.default_path()
    agent = AgentClient(sock)
    await agent.connect()
    ident = await agent.identity()

    backend = KsefcioBackend(args.backend, agent, cert_b64=ident.cert_b64, verify=not args.insecure)
    me = await backend.get_me()
    wrapped = me.get("wrapped_aes_key")
    if not wrapped:
        raise BackendError(
            409,
            "backend has no wrapped AES key for this identity yet — "
            "log in via the web UI once to set it up",
        )
    await agent.unwrap_aes(base64.b64decode(wrapped))

    state = tools.ShimState(
        agent=agent, backend=backend,
        identity=me.get("identity", ident.identity),
        name=me.get("name", ident.name),
        nips=list(me.get("nips") or []),
    )
    return agent, backend, state


async def _dispatch(args: argparse.Namespace, state: tools.ShimState) -> Any:
    payload = _read_structured(args)
    command = args.command
    # The help promises dashes and a PL prefix are fine, so honour that before
    # anything compares the NIP against the identity's canonical list.
    if getattr(args, "nip", None):
        args.nip = normalize.nip(args.nip)

    if command == "list-entities":
        return await tools.list_entities(state)
    if command == "list-invoices":
        return await tools.list_invoices(
            state, args.nip, include_ignored=args.include_ignored,
            only_unpaid=args.only_unpaid, since=args.since, limit=args.limit,
            role=args.role)
    if command == "get-invoice":
        return await tools.get_invoice(state, args.nip, args.ksef_ref)
    if command == "unpaid-summary":
        return await tools.unpaid_summary(state, args.nip, args.role)
    if command == "list-invoice-series":
        return await tools.list_invoice_series(state, args.nip)
    if command == "next-invoice-number":
        return await tools.next_invoice_number(state, args.nip, args.template, args.year)
    if command == "list-drafts":
        return await tools.list_drafts(state, args.nip)
    if command == "delete-draft":
        return await tools.delete_draft(state, args.nip, args.draft_id)
    if command == "create-draft":
        xml = Path(args.xml_file).read_text() if args.xml_file else payload.get("xml", "")
        return await tools.create_draft(state, args.nip, xml, note=args.note)
    if command == "create-invoice":
        if not payload:
            raise ValueError(
                "create-invoice needs a JSON object with at least buyer, seller "
                "and lines — pass it via --json, --json-file or stdin"
            )
        missing = [k for k in ("buyer", "lines") if k not in payload]
        if missing:
            raise ValueError(f"missing required field(s): {', '.join(missing)}")
        if args.note and "note" not in payload:
            payload["note"] = args.note
        return await tools.create_invoice(state, args.nip, **payload)

    raise ValueError(f"unknown command {command!r}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ksefcio",
        description="Talk to ksefcio from a program. JSON on stdout, diagnostics on stderr.",
        epilog=(
            f"exit codes: {EXIT_OK} ok, {EXIT_ERROR} error, {EXIT_USAGE} usage, "
            f"{EXIT_AGENT_UNREACHABLE} agent unreachable, {EXIT_BACKEND} backend, "
            f"{EXIT_INVALID} invalid input"
        ),
    )
    parser.add_argument("--backend", required=True, help="ksefcio backend base URL")
    parser.add_argument("--socket", help="agent socket (default: $XDG_RUNTIME_DIR/ksefcio-agent.sock)")
    parser.add_argument("--insecure", action="store_true", help="skip TLS verification")
    parser.add_argument("--json", help="structured arguments as a JSON string")
    parser.add_argument("--json-file", metavar="PATH",
                        help="structured arguments from a file; '-' reads stdin")
    parser.add_argument("-v", "--verbose", action="store_true", help="diagnostics on stderr")

    sub = parser.add_subparsers(dest="command", required=True)

    def with_nip(name: str, help_text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text)
        p.add_argument("nip", help="10-digit NIP (dashes and a PL prefix are fine)")
        return p

    sub.add_parser("list-entities", help="identity and accessible NIPs")

    p = with_nip("list-invoices", "invoices for a NIP")
    p.add_argument("--role", default="buyer", choices=["buyer", "seller", "all"])
    p.add_argument("--since", help="ISO date; only invoices issued on or after")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--include-ignored", action="store_true")
    p.add_argument("--only-unpaid", action="store_true")

    p = with_nip("get-invoice", "one invoice in full")
    p.add_argument("ksef_ref", help="KSeF number")

    p = sub.add_parser("unpaid-summary", help="unpaid totals")
    p.add_argument("nip", nargs="?", help="omit to sum across all accessible NIPs")
    p.add_argument("--role", default="buyer", choices=["buyer", "seller"])

    with_nip("list-invoice-series", "numbering series in use, discovered from KSeF")

    p = with_nip("next-invoice-number", "next free number in a series")
    p.add_argument("template", help='e.g. "PZ-{n}/{yyyy}"')
    p.add_argument("--year", type=int)

    with_nip("list-drafts", "drafts awaiting review")

    p = with_nip("delete-draft", "discard a draft")
    p.add_argument("draft_id")

    p = with_nip("create-draft", "store ready-made FA(3) XML as a draft")
    p.add_argument("--xml-file", help="read the XML from a file")
    p.add_argument("--note", help="shown next to the invoice during review")

    p = with_nip("create-invoice", "build an FA(3) invoice and store it as a draft")
    p.add_argument("--note", help="shown next to the invoice during review")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        stream=sys.stderr,
        format="%(levelname)s %(name)s %(message)s",
    )

    async def run() -> int:
        agent = backend = None
        try:
            agent, backend, state = await _connect(args)
            return _emit(await _dispatch(args, state))
        except AgentError as e:
            if e.code == "agent_unreachable":
                return _fail(
                    EXIT_AGENT_UNREACHABLE, e.code,
                    f"{e}. Start it with: ksefcio-agent --cert <cert.pem> --key <key.pem>",
                )
            return _fail(EXIT_ERROR, e.code, str(e))
        except BackendError as e:
            return _fail(EXIT_BACKEND, "backend_error", str(e))
        except httpx.HTTPError as e:
            # A refused connection or a timeout is the backend being unavailable,
            # not a bug here. Callers need to tell those apart to decide whether
            # retrying is worth anything.
            return _fail(EXIT_BACKEND, "backend_unreachable",
                         f"could not reach the ksefcio backend: {type(e).__name__}: {e}")
        except (ValueError, KeyError) as e:
            return _fail(EXIT_INVALID, "invalid_input", str(e))
        except Exception as e:  # noqa: BLE001 - the CLI boundary
            log.exception("unexpected failure")
            return _fail(EXIT_ERROR, "internal_error", f"{type(e).__name__}: {e}")
        finally:
            if backend is not None:
                await backend.aclose()
            if agent is not None:
                await agent.close()

    try:
        return asyncio.run(run())
    except KeyboardInterrupt:
        return _fail(EXIT_ERROR, "interrupted", "interrupted")


if __name__ == "__main__":
    sys.exit(main())
