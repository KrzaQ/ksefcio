"""create_invoice called through the MCP layer, as a Claude session calls it.

The other tests call tools.create_invoice directly. They cannot see an argument
that the shim passes to the wrong parameter, and that is how the shim once sent
the payment method as the due date.
"""

from lxml import etree

from ksefcio_client.fa3 import NS
from ksefcio_client.mcp_shim import _build_mcp
from .test_create_invoice import (  # noqa: F401
    BUYER, LINES, OUR_NIP, SELLER, agent, make_state, stored_xml,
)

ACCOUNT = "61109010140000071219812874"


async def call(state, **extra) -> etree._Element:
    await _build_mcp(state).call_tool("create_invoice", {
        "nip": OUR_NIP, "buyer": BUYER, "lines": LINES, "seller": SELLER,
        "number": "FV 1/2026", "issue_date": "2026-08-30", **extra,
    })
    return etree.fromstring((await stored_xml(state)).encode())


def text(root, tag):
    return root.findtext(f".//{{{NS}}}{tag}")


async def test_each_argument_reaches_its_own_field(agent):  # noqa: F811
    root = await call(
        make_state(agent), sale_date="2026-08-29", due_date="2026-09-13",
        bank_account=ACCOUNT, payment_method="1", buyer_reference="BOROWIK-01",
    )
    assert text(root, "P_6") == "2026-08-29"
    assert text(root, "Termin") == "2026-09-13"
    assert text(root, "NrRB") == ACCOUNT
    assert text(root, "FormaPlatnosci") == "1"
    assert text(root, "IDNabywcy") == "BOROWIK-01"


async def test_a_period_reaches_the_invoice(agent):  # noqa: F811
    root = await call(make_state(agent), period_from="2026-08-01", period_to="2026-08-31")
    assert text(root, "P_6_Od") == "2026-08-01"
    assert text(root, "P_6_Do") == "2026-08-31"


async def test_an_exchange_rate_reaches_the_invoice(agent):  # noqa: F811
    for rate in ("4.3210", "4,3210", 4.321):
        root = await call(make_state(agent), currency="eur", exchange_rate=rate)
        assert text(root, "KodWaluty") == "EUR"
        assert float(text(root, "KursWaluty")) == 4.321
        assert text(root, "P_14_1W") == "3975.32"  # 920.00 x 4.321
