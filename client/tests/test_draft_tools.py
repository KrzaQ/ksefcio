"""Draft tools: the agent can create and discard, but never send.

The safety story for the whole feature rests on that boundary, so it is worth
asserting that nothing here reaches KSeF and that the stored blob is exactly the
XML handed in — a draft that quietly differs from what was reviewed would defeat
the point of reviewing it.
"""

import base64
import json

import pytest

from ksefcio_client import crypto, tools

OUR_NIP = "9910439312"

SAMPLE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<Faktura xmlns="http://crd.gov.pl/wzor/2023/06/29/12648/"><Fa><P_2>FV 1/2026</P_2></Fa></Faktura>"""


class FakeAgent:
    """Real crypto, fixed key — so blobs are genuinely opaque to the fake backend."""

    def __init__(self):
        self.key = b"\x01" * 32

    async def encrypt(self, plaintext: bytes) -> bytes:
        return crypto.encrypt_blob(self.key, plaintext)

    async def decrypt(self, blob: bytes) -> bytes:
        return crypto.decrypt_blob(self.key, blob)


class FakeBackend:
    def __init__(self):
        self.drafts: dict[str, bytes] = {}
        self.calls: list[str] = []

    async def put_draft(self, nip, draft_id, encrypted_blob):
        self.calls.append(f"put:{nip}/{draft_id}")
        self.drafts[draft_id] = encrypted_blob
        return {"draft_id": draft_id, "created_at": "2026-08-01 10:00:00"}

    async def list_drafts(self, nip):
        self.calls.append(f"list:{nip}")
        return [
            {
                "draft_id": k,
                "encrypted_blob": base64.b64encode(v).decode(),
                "created_at": "2026-08-01 10:00:00",
            }
            for k, v in self.drafts.items()
        ]

    async def delete_draft(self, nip, draft_id):
        self.calls.append(f"delete:{nip}/{draft_id}")
        self.drafts.pop(draft_id, None)
        return {"ok": True}


@pytest.fixture
def state():
    return tools.ShimState(
        agent=FakeAgent(),
        backend=FakeBackend(),
        identity=OUR_NIP,
        name="Marek Wisniewski",
        nips=[OUR_NIP],
    )


async def test_create_draft_stores_the_xml_verbatim(state):
    result = await tools.create_draft(state, OUR_NIP, SAMPLE_XML, note="monthly retainer")
    blob = state.backend.drafts[result["draft_id"]]
    payload = json.loads(await state.agent.decrypt(blob))
    assert payload["xml"] == SAMPLE_XML
    assert payload["note"] == "monthly retainer"


async def test_create_draft_never_contacts_ksef(state):
    """The only backend call is storing a blob."""
    await tools.create_draft(state, OUR_NIP, SAMPLE_XML)
    assert len(state.backend.calls) == 1
    assert state.backend.calls[0].startswith("put:")


async def test_create_draft_says_it_is_not_sent(state):
    result = await tools.create_draft(state, OUR_NIP, SAMPLE_XML)
    assert result["status"] == "awaiting review"
    assert "cannot send" in result["next_step"]


async def test_draft_ids_are_unique(state):
    a = await tools.create_draft(state, OUR_NIP, SAMPLE_XML)
    b = await tools.create_draft(state, OUR_NIP, SAMPLE_XML)
    assert a["draft_id"] != b["draft_id"]
    assert len(state.backend.drafts) == 2


@pytest.mark.parametrize("xml", ["", "   ", "\n"])
async def test_create_draft_rejects_empty_xml(state, xml):
    with pytest.raises(ValueError, match="must not be empty"):
        await tools.create_draft(state, OUR_NIP, xml)


async def test_create_draft_rejects_unknown_nip(state):
    with pytest.raises(ValueError, match="unknown NIP"):
        await tools.create_draft(state, "9999999999", SAMPLE_XML)


async def test_list_drafts_returns_summaries(state):
    created = await tools.create_draft(state, OUR_NIP, SAMPLE_XML, note="hello")
    listed = await tools.list_drafts(state, OUR_NIP)
    assert listed["count"] == 1
    row = listed["drafts"][0]
    assert row["draft_id"] == created["draft_id"]
    assert row["note"] == "hello"
    assert row["xml_bytes"] == len(SAMPLE_XML)


async def test_list_drafts_skips_undecryptable_rows(state):
    """One corrupt blob must not take the whole listing down with it."""
    await tools.create_draft(state, OUR_NIP, SAMPLE_XML)
    state.backend.drafts["corrupt"] = b"not a valid blob"
    listed = await tools.list_drafts(state, OUR_NIP)
    assert listed["count"] == 1


async def test_delete_draft(state):
    created = await tools.create_draft(state, OUR_NIP, SAMPLE_XML)
    await tools.delete_draft(state, OUR_NIP, created["draft_id"])
    assert state.backend.drafts == {}
