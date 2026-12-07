"""Async HTTP client for the ksefcio backend.

Every request is signed via the local agent (which holds the private key).
The signed message is METHOD\\nPATH[?QUERY]\\nTIMESTAMP\\nSHA256(BODY) — must
match backend/src/ksefcio/auth.py exactly.
"""
import base64
import json
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from ksefcio_client.agent_client import AgentClient


class BackendError(RuntimeError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"HTTP {status}: {message}")
        self.status = status


class KsefcioBackend:
    def __init__(self, base_url: str, agent: AgentClient, cert_b64: str, verify: bool = True) -> None:
        self.base_url = base_url.rstrip("/")
        self.agent = agent
        self.cert_b64 = cert_b64
        # Reasonable defaults: 30s for the wrapped-key fetch + full invoice listings.
        self._client = httpx.AsyncClient(timeout=30.0, verify=verify, base_url=self.base_url)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "KsefcioBackend":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    def _canonical_path(self, url: str) -> str:
        """Mirror FastAPI's request.url.path[+query] used in auth.py:170."""
        parts = urlsplit(url)
        return parts.path + (f"?{parts.query}" if parts.query else "")

    async def _signed_request(
        self, method: str, path: str, content: bytes = b""
    ) -> httpx.Response:
        url = f"{self.base_url}{path}"
        signed_path = self._canonical_path(url)
        ts = int(time.time())
        # Sign the exact bytes that go on the wire — building the body here rather
        # than letting httpx serialize it is what keeps the signature honest.
        signature = await self.agent.sign_request(method, signed_path, ts, content)

        headers = {
            "X-Cert": self.cert_b64,
            "X-Timestamp": str(ts),
            "X-Signature": base64.b64encode(signature).decode(),
        }
        if content:
            headers["Content-Type"] = "application/json"
        return await self._client.request(method, path, headers=headers, content=content)

    async def _get_json(self, path: str) -> Any:
        resp = await self._signed_request("GET", path)
        if resp.status_code >= 400:
            raise BackendError(resp.status_code, resp.text)
        return resp.json()

    async def get_me(self) -> dict:
        """Returns {identity, name, has_wrapped_key, wrapped_aes_key, cert_fingerprint, nips}."""
        return await self._get_json("/api/users/me")

    async def _send_json(self, method: str, path: str, payload: Any) -> Any:
        content = json.dumps(payload, separators=(",", ":")).encode()
        resp = await self._signed_request(method, path, content)
        if resp.status_code >= 400:
            raise BackendError(resp.status_code, resp.text)
        return resp.json()

    async def _delete(self, path: str) -> Any:
        resp = await self._signed_request("DELETE", path)
        if resp.status_code >= 400:
            raise BackendError(resp.status_code, resp.text)
        return resp.json()

    async def list_drafts(self, nip: str) -> list[dict]:
        """Returns drafts with encrypted_blob (base64), newest first."""
        return await self._get_json(f"/api/drafts/{nip}")

    async def put_draft(self, nip: str, draft_id: str, encrypted_blob: bytes) -> dict:
        return await self._send_json(
            "PUT",
            f"/api/drafts/{nip}/{draft_id}",
            {"encrypted_blob": base64.b64encode(encrypted_blob).decode()},
        )

    async def delete_draft(self, nip: str, draft_id: str) -> dict:
        return await self._delete(f"/api/drafts/{nip}/{draft_id}")

    async def list_invoices(self, nip: str, include_ignored: bool = True) -> list[dict]:
        """Returns invoices with encrypted_blob (base64). include_ignored=True by default —
        the shim filters client-side so it can fold corrections regardless of ignore state."""
        suffix = "?include_ignored=true" if include_ignored else ""
        return await self._get_json(f"/api/invoices/{nip}{suffix}")

    async def patch_invoice_flags(
        self, nip: str, ksef_ref: str, *, paid: bool | None = None, ignored: bool | None = None
    ) -> dict:
        """Set the paid and/or ignored flag. The flags are plain columns on the
        server, outside the encrypted blob, so this needs no AES key."""
        payload = {k: v for k, v in (("paid", paid), ("ignored", ignored)) if v is not None}
        return await self._send_json("PATCH", f"/api/invoices/{nip}/{ksef_ref}", payload)
