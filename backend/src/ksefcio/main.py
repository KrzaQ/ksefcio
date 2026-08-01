import base64
import logging
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from ksefcio.auth import (
    DEV_MODE,
    AuthenticatedUser,
    assert_dev_mode_is_safe,
    get_authenticated_user,
)
from ksefcio.db import (
    delete_draft,
    get_db,
    get_drafts,
    get_invoices,
    get_user,
    get_user_nips,
    init_db,
    update_invoice_flags,
    update_wrapped_key,
    upsert_draft,
    upsert_invoice,
)
from ksefcio.ksef_auth import router as ksef_auth_router
from ksefcio.ksef_proxy import close_ksef_client
from ksefcio.ksef_proxy import router as ksef_router


log = logging.getLogger("ksefcio")


@asynccontextmanager
async def lifespan(app: FastAPI):
    assert_dev_mode_is_safe()
    if DEV_MODE:
        log.warning(
            "KSEFCIO_DEV is set: certificate chain verification is DISABLED. "
            "KSeF API: %s",
            os.environ.get("KSEF_API_URL", "(default: api-test)"),
        )
    await init_db()
    yield
    await close_ksef_client()


app = FastAPI(title="ksefcio", lifespan=lifespan)

if os.environ.get("KSEFCIO_DEV"):
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

app.include_router(ksef_auth_router)  # must be before ksef_router (catch-all)
app.include_router(ksef_router)


# --- User endpoints ---


class WrappedKeyRequest(BaseModel):
    wrapped_aes_key: str  # base64


@app.get("/api/users/me")
async def get_me(user: AuthenticatedUser = Depends(get_authenticated_user), db=Depends(get_db)):
    db_user = await get_user(db, user.identity)
    if not db_user:
        raise HTTPException(404, "User not found")
    nips = await get_user_nips(db, user.identity)
    return {
        "identity": db_user["identity"],
        "name": db_user["name"],
        "has_wrapped_key": db_user["wrapped_aes_key"] is not None,
        "wrapped_aes_key": (
            base64.b64encode(db_user["wrapped_aes_key"]).decode()
            if db_user["wrapped_aes_key"]
            else None
        ),
        "cert_fingerprint": db_user["cert_fingerprint"],
        "nips": nips,
    }


@app.post("/api/users/me/wrapped-key")
async def set_wrapped_key(
    req: WrappedKeyRequest,
    user: AuthenticatedUser = Depends(get_authenticated_user),
    db=Depends(get_db),
):
    await update_wrapped_key(
        db, user.identity, base64.b64decode(req.wrapped_aes_key), user.cert_fingerprint
    )
    return {"ok": True}


# --- Invoice endpoints ---


class InvoiceUpsert(BaseModel):
    encrypted_blob: str  # base64


class InvoiceFlags(BaseModel):
    ignored: bool | None = None
    paid: bool | None = None


NIP_PATTERN = re.compile(r"^\d{10}$")


def validate_nip(nip: str) -> str:
    if not NIP_PATTERN.match(nip):
        raise HTTPException(400, "NIP must be exactly 10 digits")
    return nip


@app.get("/api/invoices/{nip}")
async def list_invoices(
    nip: str,
    include_ignored: bool = False,
    user: AuthenticatedUser = Depends(get_authenticated_user),
    db=Depends(get_db),
):
    validate_nip(nip)
    invoices = await get_invoices(db, user.identity, nip, include_ignored)
    return [
        {
            "id": inv["id"],
            "ksef_ref": inv["ksef_ref"],
            "ignored": bool(inv["ignored"]),
            "paid": bool(inv["paid"]),
            "encrypted_blob": base64.b64encode(inv["encrypted_blob"]).decode(),
            "created_at": inv["created_at"],
            "updated_at": inv["updated_at"],
        }
        for inv in invoices
    ]


@app.put("/api/invoices/{nip}/{ksef_ref:path}")
async def upsert_invoice_endpoint(
    nip: str,
    ksef_ref: str,
    req: InvoiceUpsert,
    user: AuthenticatedUser = Depends(get_authenticated_user),
    db=Depends(get_db),
):
    validate_nip(nip)
    inv = await upsert_invoice(db, user.identity, nip, ksef_ref, base64.b64decode(req.encrypted_blob))
    return {
        "ksef_ref": inv["ksef_ref"],
        "ignored": bool(inv["ignored"]),
        "paid": bool(inv["paid"]),
    }


@app.patch("/api/invoices/{nip}/{ksef_ref:path}")
async def patch_invoice(
    nip: str,
    ksef_ref: str,
    req: InvoiceFlags,
    user: AuthenticatedUser = Depends(get_authenticated_user),
    db=Depends(get_db),
):
    validate_nip(nip)
    await update_invoice_flags(db, user.identity, nip, ksef_ref, req.ignored, req.paid)
    return {"ok": True}


# --- Draft endpoints ---
#
# Outbound invoices awaiting review. The server sees only opaque blobs, exactly
# as with invoices; there is no status column because existence is the state.


class DraftUpsert(BaseModel):
    encrypted_blob: str  # base64


# Draft IDs are chosen by the client (a UUID in practice). Constrain the shape so
# one cannot smuggle path separators through the {draft_id:path} converter.
DRAFT_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def validate_draft_id(draft_id: str) -> str:
    if not DRAFT_ID_PATTERN.match(draft_id):
        raise HTTPException(400, "draft_id must be 1-128 chars of [A-Za-z0-9._-]")
    return draft_id


@app.get("/api/drafts/{nip}")
async def list_drafts(
    nip: str,
    user: AuthenticatedUser = Depends(get_authenticated_user),
    db=Depends(get_db),
):
    validate_nip(nip)
    drafts = await get_drafts(db, user.identity, nip)
    return [
        {
            "id": d["id"],
            "draft_id": d["draft_id"],
            "encrypted_blob": base64.b64encode(d["encrypted_blob"]).decode(),
            "created_at": d["created_at"],
            "updated_at": d["updated_at"],
        }
        for d in drafts
    ]


@app.put("/api/drafts/{nip}/{draft_id}")
async def upsert_draft_endpoint(
    nip: str,
    draft_id: str,
    req: DraftUpsert,
    user: AuthenticatedUser = Depends(get_authenticated_user),
    db=Depends(get_db),
):
    validate_nip(nip)
    validate_draft_id(draft_id)
    draft = await upsert_draft(
        db, user.identity, nip, draft_id, base64.b64decode(req.encrypted_blob)
    )
    return {"draft_id": draft["draft_id"], "created_at": draft["created_at"]}


@app.delete("/api/drafts/{nip}/{draft_id}")
async def delete_draft_endpoint(
    nip: str,
    draft_id: str,
    user: AuthenticatedUser = Depends(get_authenticated_user),
    db=Depends(get_db),
):
    validate_nip(nip)
    validate_draft_id(draft_id)
    if not await delete_draft(db, user.identity, nip, draft_id):
        raise HTTPException(404, "Draft not found")
    return {"ok": True}


# --- Static files (production: serve built Vue app) ---


class SPAStaticFiles(StaticFiles):
    """Serve index.html for unknown paths so Vue Router deep links survive a refresh.

    Missing assets and unmatched /api paths keep their real 404 — an HTML body for a
    missing .js only turns the failure into a confusing MIME-type error.
    """

    async def get_response(self, path: str, scope):
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404 or path.startswith(("api/", "assets/")):
                raise
            response = await super().get_response("index.html", scope)

        if path.startswith("assets/"):
            # Vite content-hashes these, so a given URL never changes meaning.
            response.headers["cache-control"] = "public, max-age=31536000, immutable"
        else:
            # index.html names the hashed bundles: a cached shell pins the whole app
            # to an old version, which looks like a deploy that silently did nothing.
            response.headers["cache-control"] = "no-cache"
        return response


STATIC_DIR = Path(__file__).parent / "static"
if STATIC_DIR.is_dir():
    app.mount("/", SPAStaticFiles(directory=STATIC_DIR, html=True), name="static")
