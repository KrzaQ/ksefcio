"""ksefcio MCP shim (stdio transport).

Spawned by Claude per session. Connects to the local ksefcio-agent for crypto,
talks to the ksefcio backend over HTTP, and exposes MCP tools. The tools read
invoices, set their paid and ignored flags, and create and delete drafts. None
of them can send anything to KSeF. The shim holds no secrets itself. Everything
sensitive stays in the agent.
"""
import argparse
import asyncio
import base64
import logging
import os
import sys
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from ksefcio_client import socket_path, tools
from ksefcio_client.agent_client import AgentClient, AgentError
from ksefcio_client.ksef_backend import KsefcioBackend

log = logging.getLogger("ksefcio.shim")


async def _initialize(backend_url: str, sock: Path, verify_tls: bool) -> tools.ShimState:
    agent = AgentClient(sock)
    try:
        await agent.connect()
        ident = await agent.identity()
        log.info("agent: identity=%s name=%s key_type=%s", ident.identity, ident.name, ident.key_type)

        backend = KsefcioBackend(backend_url, agent, cert_b64=ident.cert_b64, verify=verify_tls)
        me = await backend.get_me()
        wrapped_b64 = me.get("wrapped_aes_key")
        if not wrapped_b64:
            await backend.aclose()
            await agent.close()
            raise RuntimeError(
                "ksefcio backend has no wrapped_aes_key for this identity yet — "
                "log in via the web UI once to set it up."
            )
        await agent.unwrap_aes(base64.b64decode(wrapped_b64))
        log.info("aes key unwrapped; nips=%s", me.get("nips"))

        return tools.ShimState(
            agent=agent,
            backend=backend,
            identity=me.get("identity", ident.identity),
            name=me.get("name", ident.name),
            nips=list(me.get("nips") or []),
        )
    except Exception:
        await agent.close()
        raise


def _build_mcp(state: tools.ShimState) -> FastMCP:
    mcp = FastMCP(
        "ksefcio",
        instructions=(
            f"ksefcio: Polish KSeF invoice browser for identity {state.identity} ({state.name}). "
            f"Available NIPs: {', '.join(state.nips) or '(none synced yet)'}. "
            "All data is end-to-end encrypted; this server decrypts via a local agent."
        ),
    )

    @mcp.tool()
    async def list_entities() -> dict[str, Any]:
        """List the NIPs (Polish tax IDs) this identity has access to in ksefcio.
        Returns the identity, display name, and the list of NIPs whose invoices can be queried."""
        return await tools.list_entities(state)

    @mcp.tool()
    async def list_invoices(
        nip: str,
        include_ignored: bool = False,
        only_unpaid: bool = False,
        since: str | None = None,
        limit: int = 50,
        role: str = "buyer",
    ) -> dict[str, Any]:
        """List invoices for a given NIP, with corrections folded into their parents.

        Args:
            nip: 10-digit Polish tax ID. Must be one of list_entities().nips.
            include_ignored: include invoices the user marked as ignored (default false).
            only_unpaid: drop invoices the user already marked as paid (default false).
            since: ISO date (YYYY-MM-DD); only invoices with issue_date >= since are returned.
            limit: maximum number of rows to return (default 50).
            role: which side of the invoice this NIP is on. "buyer" (default) =
                payables, invoices we received and may owe money on. "seller" =
                receivables, invoices we issued and are owed money on. "all" =
                both, but note that amounts then point in opposite directions and
                must not be summed together.

        Returns headline fields per invoice (number, dates, parties, amounts, paid/ignored flags,
        and correction info), each tagged with its role. Use get_invoice(nip, ksef_ref) for line
        items and full corrections.
        """
        return await tools.list_invoices(
            state, nip, include_ignored, only_unpaid, since, limit, role
        )

    @mcp.tool()
    async def get_invoice(nip: str, ksef_ref: str) -> dict[str, Any]:
        """Full details for one invoice, including line items and any corrections that target it.

        Args:
            nip: 10-digit Polish tax ID.
            ksef_ref: KSeF reference number (e.g. "1234567890-20260411-AB12CD-EF").
        """
        return await tools.get_invoice(state, nip, ksef_ref)

    @mcp.tool()
    async def unpaid_summary(nip: str | None = None, role: str = "buyer") -> dict[str, Any]:
        """Count and total brutto of unpaid (non-ignored, non-orphan-correction) invoices.

        Args:
            nip: 10-digit Polish tax ID to scope to. If omitted, sums across all accessible NIPs.
            role: "buyer" (default) totals payables — money we owe. "seller" totals
                receivables — money owed to us. Call it twice to report both; the
                two are not summable, so there is no combined option.
        """
        return await tools.unpaid_summary(state, nip, role)

    @mcp.tool()
    async def mark_paid(
        nip: str, ksef_refs: list[str], paid: bool = True, confirmed: bool = False
    ) -> dict[str, Any]:
        """Mark invoices as paid, or as unpaid with paid=false. This is the web
        UI's bulk "mark paid". It changes only the flag in ksefcio: it sends
        nothing to KSeF and moves no money.

        For a receivable (role "seller"), paid means the buyer has paid us.

        Without confirmed=true nothing is written. The result then lists each
        invoice with its number, parties, gross amount, and current and new
        value. Show that to the user, and call again with confirmed=true only
        after they agree.

        An invoice with corrections takes its corrections along, as in the web
        UI; those rows show the parent's ref in correction_of. A correction's
        own ref changes only that correction. If any ref is not found, the call
        fails and writes nothing.

        Args:
            nip: 10-digit Polish tax ID. Must be one of list_entities().nips.
            ksef_refs: KSeF reference numbers, as list_invoices returns them.
            paid: the new value (default true).
            confirmed: false (default) previews; true writes.
        """
        return await tools.set_flag(state, nip, ksef_refs, "paid", paid, confirmed)

    @mcp.tool()
    async def mark_ignored(
        nip: str, ksef_refs: list[str], ignored: bool = True, confirmed: bool = False
    ) -> dict[str, Any]:
        """Mark invoices as ignored, or clear the mark with ignored=false. This
        is the web UI's bulk "ignore". An ignored invoice drops out of
        list_invoices (unless include_ignored=true), unpaid_summary and the
        payment basket. Use it for an invoice that needs no payment, such as
        one that a correction brought to zero.

        Preview, confirmation, corrections and unknown refs work as in
        mark_paid.

        Args:
            nip: 10-digit Polish tax ID. Must be one of list_entities().nips.
            ksef_refs: KSeF reference numbers, as list_invoices returns them.
            ignored: the new value (default true).
            confirmed: false (default) previews; true writes.
        """
        return await tools.set_flag(state, nip, ksef_refs, "ignored", ignored, confirmed)

    @mcp.tool()
    async def create_draft(nip: str, xml: str, note: str | None = None) -> dict[str, Any]:
        """Store an FA(3) invoice as a draft for the user to review in the web UI.

        This does NOT send anything to KSeF and cannot be made to. The draft sits
        encrypted on the server until the user opens ksefcio, reads the rendered
        invoice, and accepts or rejects it themselves. Say so when reporting back:
        the invoice has not been issued, and it will not be until they act.

        Args:
            nip: 10-digit Polish tax ID to file the draft under. Must be one of
                list_entities().nips.
            xml: the complete FA(3) invoice XML. This is what gets rendered for
                review and, on acceptance, what gets sent verbatim — so it must
                be the finished document, not a sketch.
            note: optional short explanation of what this draft is and where the
                numbers came from. Shown next to the invoice during review.

        Returns the draft_id, which list_drafts and delete_draft take.
        """
        return await tools.create_draft(state, nip, xml, note)

    @mcp.tool()
    async def list_invoice_series(nip: str) -> dict[str, Any]:
        """Numbering series in use for a NIP, discovered from invoices already issued.

        Nothing is configured anywhere — this reads the numbers KSeF already holds,
        so it also picks up series issued by other software. Digit runs are shown
        collapsed to '#', e.g. "FV #/#" for "FV 12/2026".

        Args:
            nip: 10-digit Polish tax ID.
        """
        return await tools.list_invoice_series(state, nip)

    @mcp.tool()
    async def next_invoice_number(nip: str, template: str, year: int | None = None) -> dict[str, Any]:
        """The next free number in a series.

        Derived from what KSeF already holds rather than a stored counter, so it
        stays correct even when invoices are issued from other software. Pending
        drafts count as used.

        Args:
            nip: 10-digit Polish tax ID.
            template: e.g. "FV {n}/{yyyy}", "FV HR/{yyyy}/{n:04d}", "PZ {n}/{yyyy}".
                Placeholders: {n} counter (optionally zero-padded as {n:04d}),
                {yyyy}, {yy}, {mm}.
            year: defaults to the current year. Counters restart per year, so this
                selects which year's sequence to continue.
        """
        return await tools.next_invoice_number(state, nip, template, year)

    @mcp.tool()
    async def create_invoice(
        nip: str,
        buyer: dict[str, Any],
        lines: list[dict[str, Any]],
        seller: dict[str, Any] | None = None,
        number: str | None = None,
        number_template: str | None = None,
        issue_date: str | None = None,
        sale_date: str | None = None,
        period_from: str | None = None,
        period_to: str | None = None,
        due_date: str | None = None,
        bank_account: str | None = None,
        payment_method: str | None = "6",
        buyer_reference: str | None = None,
        currency: str = "PLN",
        exchange_rate: str | float | None = None,
        total_due: str | None = None,
        exemption_basis: str | None = None,
        exemption_kind: str = "ustawa",
        note: str | None = None,
    ) -> dict[str, Any]:
        """Build an FA(3) invoice and store it as a draft for the user to review.

        This does NOT send anything to KSeF and cannot be made to. The invoice is
        validated against the FA(3) schema here, so a structural problem surfaces
        now rather than as a rejection later — but it still only becomes a real
        invoice when the user accepts it in the browser. Say so when reporting
        back: nothing has been issued yet.

        Args:
            nip: 10-digit Polish tax ID to issue under. Must be one of
                list_entities().nips.
            buyer: {nip, name, address_line1, address_line2?, country?}.
            lines: list of {name, quantity, unit_price_net, vat_rate?, unit?,
                net_amount?}. vat_rate is the FA(3) code as a string — "23"
                (default), "8", "5", "0 KR", "zw", "oo" and so on, not a number.
                net_amount defaults to quantity x unit_price_net; pass it only
                when a discount makes it differ. When the agreed price is the
                gross one, pass unit_price_gross (or gross_amount) instead of
                the net fields.
            seller: same shape as buyer. Required, because the address is not
                derivable from the NIP alone.
            number: an explicit invoice number. Rejected if already used.
            number_template: alternative to `number` — derive the next free one,
                e.g. "FV {n}/{yyyy}". Exactly one of the two is required.
            issue_date, sale_date, due_date: ISO dates (YYYY-MM-DD). issue_date
                defaults to today.
            period_from, period_to: the period a continuous supply covers, such
                as monthly rent. Pass both, and then no sale_date.
            bank_account: 26-digit account number for the payment block.
            payment_method: FA(3) code, "6" (przelew) by default.
            buyer_reference: your own customer reference, stored as IDNabywcy.
            currency: ISO code, "PLN" by default.
            exchange_rate: PLN for one unit of currency, e.g. "4.4732". Required
                when currency is not PLN and any line charges VAT, because the
                invoice must then state the VAT in PLN (art. 106e ust. 11). It
                goes on every line, and the VAT in PLN is the VAT total times
                this rate. Nothing here looks the rate up or checks it: say in
                `note` which NBP table and date it comes from, so the user can
                verify it. Optional without VAT, rejected for PLN.
            exemption_basis: required when any line uses vat_rate "zw". The legal
                provision the exemption rests on, printed on the invoice — art.
                106e ust. 1 pkt 19 requires it. For residential letting (najem
                mieszkaniowy) this is usually "art. 43 ust. 1 pkt 36 ustawy o
                VAT", but confirm the wording against how the invoices are
                currently issued rather than assuming.
            exemption_kind: which kind of provision the basis is — "ustawa"
                (default, the Polish VAT act), "dyrektywa" (2006/112/WE) or
                "inna".
            total_due: overrides the computed total. Only pass it when the amount
                due genuinely differs from the sum of the lines — carrying a
                prior balance, say. The result flags the difference so the user
                can confirm it was deliberate.
            note: short explanation shown next to the invoice during review.
        """
        # By keyword: a positional call put values into the wrong fields after
        # create_invoice gained parameters in the middle.
        return await tools.create_invoice(
            state, nip, buyer, lines,
            seller=seller, number=number, number_template=number_template,
            issue_date=issue_date, sale_date=sale_date,
            period_from=period_from, period_to=period_to, due_date=due_date,
            bank_account=bank_account, payment_method=payment_method,
            buyer_reference=buyer_reference, currency=currency,
            exchange_rate=exchange_rate, total_due=total_due,
            exemption_basis=exemption_basis, exemption_kind=exemption_kind,
            note=note,
        )

    @mcp.tool()
    async def list_drafts(nip: str) -> dict[str, Any]:
        """Drafts awaiting the user's review for a NIP.

        Args:
            nip: 10-digit Polish tax ID.
        """
        return await tools.list_drafts(state, nip)

    @mcp.tool()
    async def delete_draft(nip: str, draft_id: str) -> dict[str, Any]:
        """Discard a draft awaiting review.

        Only removes a pending draft. Nothing that has reached KSeF can be deleted
        by this or any other means — issued invoices are corrected with a korekta,
        never withdrawn.

        Args:
            nip: 10-digit Polish tax ID.
            draft_id: as returned by create_draft or list_drafts.
        """
        return await tools.delete_draft(state, nip, draft_id)

    return mcp


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="ksefcio-mcp",
        description="MCP stdio shim for ksefcio. Reads private-key ops from the local agent.",
    )
    p.add_argument("--backend", default=os.environ.get("KSEFCIO_BACKEND_URL"),
                   help="ksefcio backend URL (or set KSEFCIO_BACKEND_URL)")
    p.add_argument("--socket", type=Path, default=None,
                   help=f"agent socket path (default: {socket_path.default_path()})")
    p.add_argument("--insecure", action="store_true",
                   help="skip TLS certificate verification (for dev backends)")
    p.add_argument("--verbose", action="store_true", help="log to stderr at DEBUG level")
    return p.parse_args(argv)


async def _async_main(args: argparse.Namespace) -> int:
    if not args.backend:
        print("--backend or KSEFCIO_BACKEND_URL is required", file=sys.stderr)
        return 2

    sock = args.socket or socket_path.default_path()

    try:
        state = await _initialize(args.backend, sock, verify_tls=not args.insecure)
    except AgentError as e:
        print(f"ksefcio-mcp: agent error: {e}", file=sys.stderr)
        print(f"  hint: start ksefcio-agent (socket: {sock})", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"ksefcio-mcp: initialization failed: {e}", file=sys.stderr)
        return 1

    mcp = _build_mcp(state)
    try:
        await mcp.run_stdio_async()
    finally:
        await state.backend.aclose()
        await state.agent.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )
    try:
        return asyncio.run(_async_main(args))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
