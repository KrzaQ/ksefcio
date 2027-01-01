"""MCP tool implementations. Stateless functions that operate on a ShimState."""
import asyncio
import base64
import json
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any

from ksefcio_client.agent_client import AgentClient
from ksefcio_client.invoice import (
    ROLE_BUYER,
    ROLE_SELLER,
    DecryptedInvoice,
    EffectiveInvoice,
    effective_to_detail,
    effective_to_summary,
    enrich_from_xml,
    fold_corrections,
)
from ksefcio_client import fa3, normalize, numbering
from ksefcio_client.ksef_backend import KsefcioBackend
from ksefcio_client.numbering import discover_series

log = logging.getLogger("ksefcio.shim.tools")


@dataclass
class ShimState:
    agent: AgentClient
    backend: KsefcioBackend
    identity: str
    name: str
    nips: list[str]


async def _decrypt_one(state: ShimState, nip: str, row: dict) -> DecryptedInvoice | None:
    blob = base64.b64decode(row["encrypted_blob"])
    try:
        plaintext = await state.agent.decrypt(blob)
        decoded = json.loads(plaintext)
    except Exception as e:
        log.warning("decrypt/parse failed for %s/%s: %s", nip, row.get("ksef_ref"), e)
        return None
    enrich_from_xml(decoded)
    return DecryptedInvoice.from_row(nip, row, decoded)


async def _fetch_effective(state: ShimState, nip: str) -> list[EffectiveInvoice]:
    """All effective invoices for a NIP (corrections folded). Includes ignored
    rows on the way in so folding sees the full picture; callers filter after."""
    raw = await state.backend.list_invoices(nip, include_ignored=True)
    decrypted = await asyncio.gather(*[_decrypt_one(state, nip, row) for row in raw])
    invoices = [d for d in decrypted if d is not None]
    return fold_corrections(invoices)


def _validate_nip(state: ShimState, nip: str) -> None:
    if nip not in state.nips:
        raise ValueError(
            f"unknown NIP {nip!r}; this identity has access to: {', '.join(state.nips) or '(none)'}"
        )


def _sort_key(eff: EffectiveInvoice) -> str:
    return eff.parent.data.get("issue_date") or ""


async def list_entities(state: ShimState) -> dict[str, Any]:
    return {"identity": state.identity, "name": state.name, "nips": state.nips}


def _validate_role(role: str) -> str:
    if role not in (ROLE_BUYER, ROLE_SELLER, "all"):
        raise ValueError(f"role must be {ROLE_BUYER!r}, {ROLE_SELLER!r} or 'all'; got {role!r}")
    return role


async def list_invoices(
    state: ShimState,
    nip: str,
    include_ignored: bool = False,
    only_unpaid: bool = False,
    since: str | None = None,
    limit: int = 50,
    role: str = ROLE_BUYER,
) -> dict[str, Any]:
    """Headline list. `since` is an ISO date (YYYY-MM-DD); invoices with
    issue_date >= since are kept. only_unpaid drops paid rows.

    `role` selects direction: 'buyer' (default) lists payables — invoices we
    received and may owe money on; 'seller' lists receivables we issued; 'all'
    lists both. The default is 'buyer' because that is what this tool meant
    before outbound invoicing existed, and because mixing the two silently turns
    money owed *to* us into money owed *by* us.
    """
    _validate_nip(state, nip)
    _validate_role(role)
    effective = await _fetch_effective(state, nip)

    filtered: list[EffectiveInvoice] = []
    for eff in effective:
        p = eff.parent
        if role != "all" and p.role != role:
            continue
        if not include_ignored and p.ignored:
            continue
        if only_unpaid and p.paid:
            continue
        if since and (eff.parent.data.get("issue_date") or "") < since:
            continue
        filtered.append(eff)

    filtered.sort(key=_sort_key, reverse=True)
    truncated = filtered[: max(0, limit)]
    return {
        "nip": nip,
        "total_matching": len(filtered),
        "returned": len(truncated),
        "invoices": [effective_to_summary(eff) for eff in truncated],
    }


async def get_invoice(state: ShimState, nip: str, ksef_ref: str) -> dict[str, Any]:
    _validate_nip(state, nip)
    effective = await _fetch_effective(state, nip)
    for eff in effective:
        if eff.parent.ksef_ref == ksef_ref:
            return effective_to_detail(eff)
    # Could also be a correction folded under a parent — look for it there.
    for eff in effective:
        for k in eff.corrections:
            if k.ksef_ref == ksef_ref:
                return {
                    "note": f"This is a correction folded under parent {eff.parent.ksef_ref}",
                    "parent": effective_to_detail(eff),
                }
    raise ValueError(f"invoice {ksef_ref!r} not found for NIP {nip}")


# --- Flags ---


_FLAGS = ("paid", "ignored")


async def set_flag(
    state: ShimState,
    nip: str,
    ksef_refs: list[str],
    flag: str,
    value: bool,
    confirmed: bool = False,
) -> dict[str, Any]:
    """Set `paid` or `ignored` on invoices, as the web UI's bulk action does.

    A ref of an invoice that has corrections also sets the flag on its
    corrections, because the web UI does the same. A ref of a correction sets
    only that correction.

    Without `confirmed` nothing is written: the result lists each invoice with
    its current and new value. Every ref must exist before anything is written,
    so a typo in one ref cannot leave the batch half applied.
    """
    _validate_nip(state, nip)
    if flag not in _FLAGS:
        raise ValueError(f"flag must be one of {_FLAGS}; got {flag!r}")
    refs = list(dict.fromkeys(r.strip() for r in ksef_refs if r and r.strip()))
    if not refs:
        raise ValueError("ksef_refs is empty")

    effective = await _fetch_effective(state, nip)
    by_parent = {eff.parent.ksef_ref: eff for eff in effective}
    by_correction = {k.ksef_ref: (eff, k) for eff in effective for k in eff.corrections}
    unknown = [r for r in refs if r not in by_parent and r not in by_correction]
    if unknown:
        raise ValueError(f"not found for NIP {nip}, nothing written: {unknown}")

    targets: list[tuple[DecryptedInvoice, str, str | None]] = []  # invoice, gross, via
    seen: set[str] = set()

    def add(inv: DecryptedInvoice, gross: str, via: str | None) -> None:
        if inv.ksef_ref not in seen:
            seen.add(inv.ksef_ref)
            targets.append((inv, gross, via))

    for ref in refs:
        if ref in by_parent:
            eff = by_parent[ref]
            add(eff.parent, eff.gross_amount, None)
            for k in eff.corrections:
                add(k, str(k.data.get("gross_amount", "0.00")), ref)
        else:
            _, k = by_correction[ref]
            add(k, str(k.data.get("gross_amount", "0.00")), None)

    rows = []
    for inv, gross, via in targets:
        current = getattr(inv, flag)
        rows.append({
            "ksef_ref": inv.ksef_ref,
            "invoice_number": inv.data.get("invoice_number"),
            "issue_date": inv.data.get("issue_date"),
            "role": inv.role,
            "seller_name": inv.data.get("seller_name"),
            "buyer_name": inv.data.get("buyer_name"),
            "gross_amount": gross,
            "currency": inv.data.get("currency"),
            "correction_of": via,
            "current": current,
            "new": value,
            "changes": current != value,
        })
    to_change = [r for r in rows if r["changes"]]

    if not confirmed:
        return {
            "confirmed": False,
            "flag": flag,
            "would_change": len(to_change),
            "already_set": len(rows) - len(to_change),
            "invoices": rows,
            "note": "Nothing was written. Show this to the user, then call again with confirmed=true.",
        }

    done: list[str] = []
    for r in to_change:
        try:
            await state.backend.patch_invoice_flags(nip, r["ksef_ref"], **{flag: value})
        except Exception as e:
            raise RuntimeError(
                f"failed at {r['ksef_ref']} after setting {flag}={value} on {len(done)} "
                f"invoice(s): {done}. Error: {e}"
            ) from e
        done.append(r["ksef_ref"])

    return {
        "confirmed": True,
        "flag": flag,
        "changed": len(done),
        "already_set": len(rows) - len(done),
        "invoices": rows,
    }


# --- Drafts ---
#
# The agent creates drafts; it cannot send them. Acceptance happens in the
# browser, where a human reads the rendered document and clicks. That split is
# the whole safety story: an invoice in KSeF cannot be deleted, only corrected
# by a korekta that is itself a permanent public record.


def _draft_summary(draft_id: str, row: dict, decoded: dict) -> dict[str, Any]:
    """Headline fields for listing. Derived from the stored XML by the reviewer,
    not asserted here — this is only enough to tell drafts apart in a list."""
    return {
        "draft_id": draft_id,
        "note": decoded.get("note"),
        "created_at": row.get("created_at", ""),
        "xml_bytes": len(decoded.get("xml") or ""),
    }


async def create_draft(
    state: ShimState, nip: str, xml: str, note: str | None = None
) -> dict[str, Any]:
    """Store an FA(3) invoice as a draft awaiting review in the web UI."""
    _validate_nip(state, nip)
    if not xml or not xml.strip():
        raise ValueError("xml must not be empty")

    payload: dict[str, Any] = {"xml": xml}
    if note:
        payload["note"] = note

    draft_id = str(uuid.uuid4())
    blob = await state.agent.encrypt(json.dumps(payload).encode())
    await state.backend.put_draft(nip, draft_id, blob)
    return {
        "draft_id": draft_id,
        "nip": nip,
        "status": "awaiting review",
        "next_step": (
            "Open ksefcio in a browser, review the rendered invoice under Szkice, "
            "and accept or reject it. This tool cannot send it to KSeF."
        ),
    }


async def _issued_numbers(state: ShimState, nip: str) -> list[str]:
    """Invoice numbers we have already issued under this NIP."""
    effective = await _fetch_effective(state, nip)
    numbers = []
    for eff in effective:
        if eff.parent.role != ROLE_SELLER:
            continue
        number = eff.parent.data.get("invoice_number")
        if number:
            numbers.append(number)
    # Pending drafts hold numbers that are claimed but not yet issued; leaving
    # them out would hand the same number to two drafts in a row.
    for row in await state.backend.list_drafts(nip):
        try:
            payload = json.loads(await state.agent.decrypt(base64.b64decode(row["encrypted_blob"])))
        except Exception:
            continue
        number = _invoice_number_from_xml(payload.get("xml") or "")
        if number:
            numbers.append(number)
    return numbers


def _invoice_number_from_xml(xml: str) -> str | None:
    """P_2 from an FA(3) document, without a full parse."""
    match = re.search(r"<(?:\w+:)?P_2>([^<]+)</(?:\w+:)?P_2>", xml)
    return match.group(1).strip() if match else None


async def list_invoice_series(state: ShimState, nip: str) -> dict[str, Any]:
    """Numbering series actually in use, discovered from issued invoices."""
    _validate_nip(state, nip)
    numbers = await _issued_numbers(state, nip)
    series = discover_series(numbers)
    return {
        "nip": nip,
        "series": [
            {"pattern": s.pattern, "last_number": s.last_number, "count": s.count}
            for s in series
        ],
        "note": (
            "Patterns have digit runs collapsed to '#'. To issue into a series, "
            "pass create_invoice a template such as 'FV {n}/{yyyy}' or "
            "'FV HR/{yyyy}/{n:04d}' matching the shape you want."
        ),
    }


async def next_invoice_number(
    state: ShimState, nip: str, template: str, year: int | None = None
) -> dict[str, Any]:
    """The next free number in a series, derived from KSeF rather than a counter."""
    _validate_nip(state, nip)
    year = year or date.today().year
    numbers = await _issued_numbers(state, nip)
    return {
        "nip": nip,
        "template": template,
        "year": year,
        "next_number": numbering.next_number(template, numbers, year, date.today().month),
        "considered": len(numbers),
    }


def _party_from(data: dict[str, Any], label: str) -> fa3.Party:
    try:
        return fa3.Party(
            nip=str(data["nip"]).strip(),
            name=str(data["name"]).strip(),
            address=fa3.Address(
                line1=str(data.get("address_line1", "")).strip(),
                line2=(str(data["address_line2"]).strip() if data.get("address_line2") else None),
                country=str(data.get("country", "PL")).strip() or "PL",
            ),
        )
    except KeyError as e:
        raise ValueError(f"{label} is missing required field {e.args[0]!r}")


async def create_invoice(
    state: ShimState,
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
    total_due: str | None = None,
    exemption_basis: str | None = None,
    exemption_kind: str = "ustawa",
    note: str | None = None,
    exchange_rate: str | float | None = None,
) -> dict[str, Any]:
    """Generate an FA(3) invoice and store it as a draft awaiting review."""
    _validate_nip(state, nip)

    # Callers write NIPs with dashes, IBANs with spaces and payment methods by
    # name. Cleaning it here rather than in each caller keeps the shim, the CLI
    # and anything else consistent — and stops each of them getting it slightly
    # differently.
    buyer = normalize.party(buyer)
    seller = normalize.party(seller)
    lines = [normalize.line(line) for line in lines]
    bank_account = normalize.bank_account(bank_account)
    payment_method = normalize.payment_method(payment_method)
    currency = normalize.currency(currency)
    exchange_rate = normalize.exchange_rate(exchange_rate)

    if not number and not number_template:
        raise ValueError("pass either number or number_template")

    issued = date.fromisoformat(issue_date) if issue_date else date.today()

    if not number:
        existing = await _issued_numbers(state, nip)
        number = numbering.next_number(number_template, existing, issued.year, issued.month)
    else:
        # A caller-supplied number can collide with one already issued, and KSeF
        # would reject the send with 440 Duplikat faktury after the human has
        # already approved it. Cheaper to say so now.
        if number.strip() in {n.strip() for n in await _issued_numbers(state, nip)}:
            raise ValueError(
                f"invoice number {number!r} is already used under NIP {nip}; "
                "KSeF would reject it as a duplicate"
            )

    seller_party = _party_from(seller, "seller") if seller else fa3.Party(
        nip=nip, name=state.name, address=fa3.Address(line1="", line2=None),
    )
    if not seller and not seller_party.address.line1:
        raise ValueError(
            "seller address is unknown; pass seller={nip, name, address_line1, address_line2}"
        )

    invoice = fa3.Invoice(
        number=number,
        issue_date=issued,
        sale_date=date.fromisoformat(sale_date) if sale_date else None,
        period_from=date.fromisoformat(period_from) if period_from else None,
        period_to=date.fromisoformat(period_to) if period_to else None,
        due_date=date.fromisoformat(due_date) if due_date else None,
        seller=seller_party,
        buyer=_party_from(buyer, "buyer"),
        lines=[
            fa3.LineItem(
                name=str(line.get("name", "")),
                quantity=line.get("quantity", 1),
                unit_price_net=line.get("unit_price_net"),
                vat_rate=str(line.get("vat_rate") or fa3.BASIC),
                unit=line.get("unit"),
                net_amount=line.get("net_amount"),
                unit_price_gross=line.get("unit_price_gross"),
                gross_amount=line.get("gross_amount"),
            )
            for line in lines
        ],
        currency=currency,
        bank_account=bank_account,
        payment_method=payment_method,
        buyer_reference=buyer_reference,
        total_due=total_due,
        exemption=(
            fa3.VatExemption(exemption_basis, kind=exemption_kind)
            if exemption_basis else None
        ),
        exchange_rate=exchange_rate,
    )

    try:
        xml = fa3.build_invoice_xml(invoice)
    except fa3.Fa3Error as e:
        raise ValueError(str(e))

    result = await create_draft(state, nip, xml, note=note)
    result.update({
        "invoice_number": number,
        "line_total": str(invoice.line_total()),
        "total_due": str(invoice.resolved_total()),
        "currency": currency,
    })
    if exchange_rate is not None:
        vat_in_pln = invoice.vat_in_pln()
        result["exchange_rate"] = exchange_rate
        result["vat_in_pln"] = str(vat_in_pln) if vat_in_pln is not None else None
    mismatch = invoice.total_mismatch()
    if mismatch is not None:
        # Legitimate when carrying a prior balance, wrong when it is a slip, and
        # nothing here can tell which — so say it plainly instead of guessing.
        result["total_differs_from_lines_by"] = str(mismatch)
        result["check_this"] = (
            "total_due does not match the sum of the lines. That is valid when "
            "carrying a prior balance, but confirm it was intended."
        )
    return result


async def list_drafts(state: ShimState, nip: str) -> dict[str, Any]:
    """Drafts awaiting review for a NIP."""
    _validate_nip(state, nip)
    rows = await state.backend.list_drafts(nip)

    drafts = []
    for row in rows:
        blob = base64.b64decode(row["encrypted_blob"])
        try:
            decoded = json.loads(await state.agent.decrypt(blob))
        except Exception as e:
            log.warning("decrypt/parse failed for draft %s: %s", row.get("draft_id"), e)
            continue
        drafts.append(_draft_summary(row["draft_id"], row, decoded))

    return {"nip": nip, "count": len(drafts), "drafts": drafts}


async def delete_draft(state: ShimState, nip: str, draft_id: str) -> dict[str, Any]:
    """Discard a draft. Only ever removes a pending draft — nothing that reached
    KSeF can be deleted this way, or at all."""
    _validate_nip(state, nip)
    await state.backend.delete_draft(nip, draft_id)
    return {"draft_id": draft_id, "deleted": True}


async def unpaid_summary(
    state: ShimState, nip: str | None = None, role: str = ROLE_BUYER
) -> dict[str, Any]:
    """Count + total brutto (effective payment_amount) of unpaid, non-ignored,
    non-orphan-correction invoices. Returns per-NIP breakdown plus an overall total.

    Defaults to payables ('buyer') — money we owe. Pass role='seller' for
    receivables, money owed to us. There is deliberately no 'all' here: a single
    number mixing the two directions is meaningless.
    """
    nips_to_scan = [nip] if nip else list(state.nips)
    if nip:
        _validate_nip(state, nip)
    if role not in (ROLE_BUYER, ROLE_SELLER):
        raise ValueError(
            f"role must be {ROLE_BUYER!r} (payables) or {ROLE_SELLER!r} (receivables); got {role!r}"
        )

    per_nip: list[dict[str, Any]] = []
    grand_count = 0
    grand_total = 0.0
    currency_seen: set[str] = set()

    for n in nips_to_scan:
        effective = await _fetch_effective(state, n)
        count = 0
        total = 0.0
        for eff in effective:
            p = eff.parent
            if p.role != role:
                continue
            if p.paid or p.ignored or eff.is_orphan_correction:
                continue
            amount_str = eff.payment_amount if eff.payment_amount is not None else eff.gross_amount
            try:
                total += float(amount_str)
            except (TypeError, ValueError):
                pass
            count += 1
            cur = p.data.get("currency")
            if cur:
                currency_seen.add(cur)
        per_nip.append({"nip": n, "unpaid_count": count, "unpaid_total": f"{total:.2f}"})
        grand_count += count
        grand_total += total

    return {
        "role": role,
        "direction": "payable" if role == ROLE_BUYER else "receivable",
        "per_nip": per_nip,
        "total_unpaid_count": grand_count,
        "total_unpaid_amount": f"{grand_total:.2f}",
        "currencies": sorted(currency_seen),
    }
