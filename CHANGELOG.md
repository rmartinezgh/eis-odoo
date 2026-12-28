# Changelog

All notable changes to `ph_eis` and `ph_eis_discount` will be documented in this file.

## [20.0.1.0.0] - 2026-12-28

### Added
- **Core (`ph_eis` & `ph_eis_discount`):**
  - BIR Annex B (CAS v2.2) pure-Python JSON builder using `Decimal` (`ROUND_HALF_UP`), UTF-8 encoding, automatic mixed-tax splitting (`01`, `02`, `03`, `04`) with centavo reconciliation, and `l10n_ph_invoice` Senior Citizen/PWD discount mapping via `ph_eis_discount`.
  - RS256 JWS signing over exact stored JSON bytes, SHA-256 integrity hashing, and strict ORM-level post-signing immutability on `ph.eis.document` and `account.move`.
  - Operating modes (`disabled`, `generate`, `sandbox`, `production`) with RMC 98-2026 PTI enforcement, RMC 110-2026 single-TIN-per-database guardrail, production activation checklist, and `neutralize.sql`.
- **Direct BIR Connection:**
  - `EisClient` for Authentication, Invoice Issuance, and Inquiry Result APIs with mandatory TLS verification, explicit timeouts, 10-second sandbox rate limiting, and plain-English BIR error catalog.
  - Worker-safe token caching (`SELECT ... FOR UPDATE`), batching (1–100 docs), crash-safe commit-before-send, lost-connection inquiry-first recovery, `E03`/`E14`/`E99`/5xx handling, and scheduled cron jobs.
  - In-process `MockEisServer` for automated testing without contacting real BIR servers.
- **Business Features:**
  - Credit Note reversal wizard with required BIR Correction Code (`01`–`09`), `account.move.send` (Send & Print) integration with JSON attachments and alerts, JSON preview modal, bulk actions, Downtime Recovery wizard (with CSV import & duplicate guard), Reconciliation Report, Full Data Export (`.zip` with JSON + CSV manifest), Dashboard & 9-step Setup Checklist, `l10n_ph` PDF extension with Sandbox watermark, and Filipino (`tl.po`) translation.
- **Certification:**
  - Optional `PUT /ph_eis/callback/result` endpoint (off by default) with HMAC-SHA256 verification, 10-minute replay window, and idempotent handling.
  - Sandbox Certification Runner (5-step polling / 7-step with callback) and sanitized Evidence Folder `.zip` export.
