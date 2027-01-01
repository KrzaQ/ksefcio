# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.7.0] - 2027-01-01

### Added
- The MCP shim has `mark_paid` and `mark_ignored`. They set the same flags as the web UI's bulk actions, and an invoice takes its corrections along, as in the web UI. Without `confirmed=true` they write nothing and return a preview: each invoice with its current and new value. If any ref is not found, nothing is written. The flags are plain columns on the server, so this needs no AES key and changes no encrypted data.
- `create_invoice` takes `exchange_rate`, the PLN price of one unit of the invoice currency. The invoice then states the rate on every line (`KursWaluty`) and the VAT in PLN (`P_14_1W` to `P_14_4W`), which art. 106e ust. 11 requires. An invoice in another currency that charges VAT is refused without a rate. The FA(3) schema has these fields as optional, so neither it nor KSeF reports that they are missing.
- The draft review screen shows the exchange rate and the VAT in PLN. It blocks a foreign-currency draft that charges VAT but does not state it in PLN, and it warns when the rate is missing or does not give the stated amount.
- The MCP `create_invoice` accepts `period_from` and `period_to`. The CLI already did.

### Fixed
- The MCP `create_invoice` failed on every call since 0.5.0. The shim passed its arguments by position, and the new period parameters moved each later value to the wrong field. The payment method arrived as the due date. The CLI was not affected.
- A switch of NIP during a sync stored the rest of the synced invoices under the other NIP. The sync read the active NIP again for every invoice it stored, but it kept downloading with the first NIP's KSeF session. A sync now keeps the NIP it started for. A re-download and a draft send do the same.
- The app kept one KSeF session for all NIPs. After a sync of one NIP, a re-download or a draft send for another NIP ran on the first NIP's session. Each NIP now has its own session.
- After a switch of NIP, a slow invoice or draft list for the previous NIP could arrive last and replace the new NIP's list. The app now ignores a list response that is not from its latest request.
- A sync did not check whether the backend stored each invoice. A failed store now stops the sync with an error.

## [0.6.2] - 2026-09-02

### Fixed
- The review screen reported a one-grosz discrepancy on every gross-quoted invoice. It recomputed the tax forward from each line's net instead of reading what the document states, so rent agreed at 3000.00 — net 2439.02, tax 560.98 by the "w stu" method — was reported as summing to 2999.99. The check now compares the amount due against the document's own net and tax totals, which is both correct and independent of how the price was quoted.

## [0.6.1] - 2026-09-02

### Added
- Party addresses are now read from the invoice: `get_invoice` and `list_invoices` return `seller_address_line1` / `_line2` / `seller_country` and the buyer equivalents. Anything rendering an invoice can now take every field from the document rather than stitching the addresses in from a local contact record, which silently stops matching the moment that record is edited. Existing invoices get them from the XML already in their blob — no re-sync, no KSeF request.
- The draft review screen shows both parties' addresses, and says so when the document has none. Nothing downstream validates an address, so this was the only place a wrong one could be caught, and it was not being shown.

## [0.6.0] - 2026-09-01

### Added
- Sync range picker: choose a granularity (miesiąc / kwartał / rok) and step through periods with ◀ ▶, so "poprzedni kwartał" or "zeszły rok" is a click rather than two dates typed by hand. Rolling shortcuts (ostatnie 3 / 12 miesięcy) sit alongside, since a window ending today is not calendar-aligned and stepping cannot express it. The explicit od/do inputs remain for anything irregular.
- The picker shows how many KSeF requests a range would cost, and warns past eight. The metadata budget is 20 an hour and a year of both directions spends eight of them, which was previously something you discovered by being locked out for the rest of the hour.

### Fixed
- Syncing an explicit past range moved the resume watermark backwards, so the next ordinary sync re-swept every month since — spending the request budget to learn nothing. The watermark now only ever advances.

## [0.5.2] - 2026-09-01

### Fixed
- `ghcr.io/krzaq/ksefcio:latest` now follows releases rather than the tip of master. It was published by branch builds, which stamp `BUILD_VERSION=dev`, so deploying `:latest` ran an image that could not name its own version and moved on every push whether or not anything was released. Tag builds publish it now; branch builds still publish `sha-<commit>`.

## [0.5.1] - 2026-09-01

### Fixed
- The review screen asked a cash invoice for a bank account. Cash has nowhere to pay, so the warning fired on every such invoice — and a finding that always fires is one that gets ignored, which this screen cannot afford given nothing downstream checks invoice content at all. The check now only applies to payment methods that move money to an account.

## [0.5.0] - 2026-09-01

### Added
- `ksefcio` command line — a third entry point over the same tools the MCP shim uses, for programs rather than models. JSON on stdout and nothing else, diagnostics on stderr, and exit codes that distinguish a missing agent (3) from a backend failure (4) from invalid input (5), so a caller can act on the difference without parsing error text. Structured arguments arrive as JSON via `--json`, `--json-file` or `--json-file -`.
- Invoice lines can be priced gross as well as net (`unit_price_gross` / `gross_amount`). Some prices are agreed as a round gross figure and are unreachable from the net side — at 23% nothing yields exactly 3000.00, since 2439.02 gives 2999.99 and 2439.03 gives 3000.01. The tax is then computed from the gross ("w stu"), which lands on the agreed figure exactly and avoids a permanent total-mismatch warning on the review screen.
- Invoices can state the period they cover (`period_from` / `period_to` -> `OkresFa`) as well as a single delivery date (`sale_date` -> `P_6`). FA(3) offers one or the other; the period form is the one intended for continuous supply under art. 19a ust. 3, which is what monthly rent is.
- Input is normalised before it reaches the FA(3) builder: NIPs written with dashes or a `PL` prefix, bank accounts with spaces, payment methods and VAT rates given by name (`przelew`, `zwolniony`, `23%`). Applied below both the MCP shim and the CLI, so every caller gets it identically.

### Changed
- If the invoice cannot be fetched back into ksefcio after a successful send, the success panel says so and suggests syncing, rather than failing over silently. Anything reconciling against the local store would otherwise see no invoice and conclude the draft had been rejected.

## [0.4.2] - 2026-09-01

### Added
- Pre-flight checks on the draft review screen. KSeF validates structure and nothing else, so the review screen now surfaces what nobody else will: a VAT-exempt line with no legal basis, an invoice number already issued, an issue date in the future, a counterparty NIP that fails its checksum, a total that differs from the sum of the lines, and a counterparty being invoiced for the first time. Findings that KSeF would reject outright, or that make the invoice legally incomplete, must be explicitly acknowledged before the invoice can be issued.
- FA(3) invoice generation: `ksefcio-mcp` gains `create_invoice`, which builds a complete FA(3) document from structured data and stores it as a draft. It is validated against the official schema (vendored, so no network) before it is stored, so structural mistakes surface at generation rather than as a KSeF rejection after review. Invoice numbers come from `next_invoice_number` / `list_invoice_series`, derived from what KSeF already holds plus any pending drafts — no counters, no configured series, and series issued by other software are picked up automatically.
- Counterparty NIPs are checksum-verified when generating an invoice. KSeF only checks this in production, so a typo would otherwise pass every test against the test environment and fail on the first real invoice.
- VAT-exempt invoices (`zw`) now state the legal basis for the exemption, as art. 106e ust. 1 pkt 19 requires — e.g. najem mieszkaniowy under art. 43 ust. 1 pkt 36. Pass `exemption_basis` to `create_invoice`; it is required whenever a line is exempt, and refused when no line is.
- Sending to KSeF: accepting a draft now issues the invoice. The session key is generated in the browser and wrapped with the Ministry's public key, so the invoice is encrypted client-side and the ksefcio backend still only ever proxies ciphertext. On success you get the KSeF number and a link to the UPO; on rejection, KSeF's own validation details are shown rather than a bare status code. The draft is deleted only after KSeF accepts it.
- Invoice drafts: `ksefcio-mcp` gains `create_draft`, `list_drafts` and `delete_draft`, and the invoice list gains a **Szkice** tab that renders each draft from its stored XML for review. The agent can create and discard drafts but has no way to send one — accepting happens in the browser. Sending to KSeF is not wired up yet; accepting currently just discards the draft, and the UI says so.
- Receivables: KSeF sync now pulls invoices you issued (`Subject1`) alongside those you received (`Subject2`), and the invoice list has separate **Zobowiązania** / **Należności** tabs. Direction is derived from the seller NIP rather than stored, so existing invoices need no migration.
- Custom date range for KSeF sync — leave it empty for the previous default of the last 12 months.
- MCP `list_invoices` and `unpaid_summary` take a `role` argument (`buyer` = payables, `seller` = receivables). Both default to `buyer`, preserving their previous meaning. `unpaid_summary` deliberately refuses to combine the two.
- Dev mode (`KSEFCIO_DEV=1`) skips certificate chain verification so self-signed certificates can be used against KSeF's test environment, and refuses to start unless `KSEF_API_URL` points at a known sandbox.
- `make test-certs` generates self-signed certificates for test identities; `make test` runs backend, client and frontend suites.

### Changed
- **Request signatures now cover the request body** (`METHOD\nPATH\nTIMESTAMP\nSHA256(BODY)`). A captured signature can no longer authenticate different content on the same path. The backend, frontend and agent must be updated together — an older `ksefcio-agent` will get 401s against a newer backend.
- `make dev-backend` binds `0.0.0.0` so it is reachable from inside a container; override with `DEV_HOST=127.0.0.1`.

### Fixed
- The Docker build failing at `npm ci`. `node:22-alpine` ships npm 10, which cannot represent the dependency graph the test suite needs — pkijs pins `@noble/hashes@1.4.0` while jsdom requires `^1.8.0 || ^2.0.0` — and rejects the lockfile it generates itself. The frontend build stage now uses `node:24-alpine`, whose npm 11 nests the two correctly.
- KSeF sync failing with HTTP 429. Querying two subject types doubled the number of metadata requests, which tripped both of KSeF's limits: 8 requests/second (now avoided by spacing requests ~150ms apart) and 20 requests/hour (now avoided by resuming from the last successful sync instead of re-sweeping 12 months every time — a routine sync costs 2 requests instead of 8). Setting an explicit date range still forces a full sweep.
- The image build never ran on branch pushes: the workflow triggered on `main` while the repository uses `master`, so only tag builds ever produced an image. As a result `ghcr.io/krzaq/ksefcio:latest` was never updated, and the example deploy config pinned to it. The trigger is fixed and the example now pins an explicit version, so a deploy ships a released build rather than whatever `latest` happens to be.
- The payment basket could offer to pay invoices you issued yourself once outbound invoices were synced. Transfer generation now refuses any invoice where you are the seller, independently of the UI.

## [0.3.2] - 2026-07-31

### Fixed
- Deep links and refreshes (`/invoices`, `/settings`) returning `{"detail":"Not Found"}` — the backend now serves `index.html` for paths owned by the Vue router, so an unauthenticated refresh lands on the login screen instead of raw JSON. Unmatched `/api` and missing `/assets` paths keep their real 404.
- Browsers pinning the app to an old version after a deploy: `index.html` is now served with `Cache-Control: no-cache` so the shell revalidates (cheap 304s via the existing ETag). Content-hashed `/assets` are marked `immutable` instead.

### Changed
- After unlocking, you return to the page you originally asked for rather than always landing on `/invoices`.

## [0.3.1] - 2026-07-31

### Fixed
- KSeF sync failing with HTTP 400 (`'dateRange' must not exceed 3 months`) when a chunk started on the 31st of a month — adding 3 months overflowed into the following month (2026-01-31 → 2026-05-01), so the day is now clamped to the end of the target month.

## [0.3.0] - 2026-05-12

### Added
- Local credential agent (`client/`) — holds the KSeF private key and AES key in memory and exposes crypto ops (identity, sign_request, unwrap_aes, decrypt) over a Unix socket at `$XDG_RUNTIME_DIR/ksefcio-agent.sock`. Supports both EC (static-static ECDH + AES-KW, ECDSA P1363) and RSA (RSA-OAEP unwrap, PKCS1v15 sign) paths. Runs foreground by default; `--daemon` double-forks after passphrase entry.
- MCP shim (`ksefcio-mcp`) — stdio MCP server that talks to the ksefcio backend over HTTP and routes all crypto through the local agent. Read-only tools: `list_entities`, `list_invoices`, `get_invoice`, `unpaid_summary`. Corrections (KOR) are folded into their parents the same way the frontend does it, with defensive re-extraction of critical fields from the embedded FA(3) XML when stored JSON is stale.

## [0.2.0] - 2026-04-15

### Added
- Fold correction invoices (KOR) into the invoice they correct — parent row shows summed effective amounts, corrections listed in the detail view with signed deltas.
- "KOR ×N" badge on corrected invoices and "Korekta do X" badge on orphan corrections (parent not in DB).
- Warning icon when paid/ignored flags don't match between a parent and its corrections; toggling the parent cascades to its corrections.
- Brutto and Do zapłaty amounts in the invoice detail view and per line item.
- Redownload from KSeF now cascades to all corrections of the selected invoice.

### Fixed
- KSeF sync no longer redownloads locally-ignored invoices.

## [0.1.0] - 2026-04-11

### Added
- First tagged release.
- KSeF authentication via certificate + encrypted private key.
- Zero-knowledge server: invoices encrypted client-side with an AES key wrapped by the user's certificate public key.
- Invoice sync from KSeF (last 12 months), list/sort/filter, inline detail expansion with line items.
- Multi-select invoices with bulk actions: mark paid, mark ignored, generate mBank transfer CSV (capped at 32 per file).
- Per-NIP bank account and configurable transfer title template.
- Payment amount (DoZaplaty) extraction for invoices where it differs from gross (e.g. notarial with PCC).
- CI/CD pipeline: GitHub Actions builds and pushes Docker images to `ghcr.io/krzaq/ksefcio` on push to main and on version tags.
- Version + commit SHA baked into the build and shown in the footer.

[Unreleased]: https://github.com/KrzaQ/ksefcio/compare/v0.7.0...HEAD
[0.7.0]: https://github.com/KrzaQ/ksefcio/compare/v0.6.2...v0.7.0
[0.6.2]: https://github.com/KrzaQ/ksefcio/compare/v0.6.1...v0.6.2
[0.6.1]: https://github.com/KrzaQ/ksefcio/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/KrzaQ/ksefcio/compare/v0.5.2...v0.6.0
[0.5.2]: https://github.com/KrzaQ/ksefcio/compare/v0.5.1...v0.5.2
[0.5.1]: https://github.com/KrzaQ/ksefcio/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/KrzaQ/ksefcio/compare/v0.4.2...v0.5.0
[0.4.2]: https://github.com/KrzaQ/ksefcio/compare/v0.3.2...v0.4.2
[0.3.2]: https://github.com/KrzaQ/ksefcio/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/KrzaQ/ksefcio/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/KrzaQ/ksefcio/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/KrzaQ/ksefcio/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/KrzaQ/ksefcio/releases/tag/v0.1.0
