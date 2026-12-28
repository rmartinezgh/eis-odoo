# Security Architecture & Threat Model (`ph_eis`)

## 1. Direct Taxpayer-Only Architecture (RMC 110-2026)

- All cryptographic signing, encryption, validation, and HTTPS communication execute directly inside the taxpayer's own Odoo server.
- Zero vendor cloud, middleware, shared gateway, proxy, IAP, or telemetry endpoints exist anywhere in the codebase.
- `res.company` enforces a database-wide single-TIN constraint: only one 9-digit Philippine TIN (and its registered branches) can activate EIS per Odoo database.

## 2. Cryptographic Controls & BIR Protocol Notes

| Primitive | Implementation | Security Note |
|---|---|---|
| Randomness | Python `secrets` (CSPRNG) | Used for `EisUniqueId` control chars, `submitId` hex, and 32-char `authKey`. Never uses `random`. |
| JWS Signing | RS256 (RSA PKCS#1 v1.5 + SHA-256) | Signs exact stored UTF-8 JSON bytes with BIR `kid`. |
| Auth Encryption | RSA-2048 PKCS#1 v1.5 | Enforces strict <=245-byte plaintext limit before encryption. |
| Request Integrity | HMAC-SHA256 | Constant-time `hmac.compare_digest` used on incoming callbacks. |
| Transport Security | HTTPS with `verify=True` | TLS certificate verification and explicit timeouts are mandatory on every request. |
| Payload Encryption | AES-256-CBC + PKCS7 | **BIR Protocol Constraint (Fixed IV):** The BIR EIS API specification mandates deriving the 16-byte CBC IV directly from the first 16 bytes of the 32-byte key (`authKey` or `sessionKey`). This fixed-IV construction is a BIR protocol requirement and must not be altered, or BIR will fail decryption (`E21`/`FRS002`). Its risk is mitigated by TLS 1.2+/1.3 transport encryption, per-login freshly generated 32-char `authKey`, and 6-hour rotating BIR `sessionKey`s. |

## 3. Secret Storage & Log Sanitization

- Passwords, Application Secret Keys, and RSA Private Keys default to server environment variables or `odoo.conf`, and are never stored as plaintext in PostgreSQL.
- Optional encrypted DB storage uses Fernet derived from an external `PH_EIS_MASTER_KEY` kept outside the database.
- Cached `authToken` and `sessionKey` are stored encrypted at rest and wiped automatically by `ph_eis/data/neutralize.sql` on database copies.
- `ph.eis.log` is append-only (`write` and `unlink` blocked) and applies regex scrubbing (`sanitize_log_message`) so passwords, private keys, tokens, session keys, and `Bearer` HMAC headers never enter audit logs.

## 4. Access Control & Immutability

- Role separation via three groups: **EIS User** (validate/queue/view), **EIS Manager** (retry, downtime recovery, bulk export), **EIS Administrator** (credentials, operating modes, sandbox certification runner).
- Multi-company record rules apply to every persistent model (`ph.eis.document`, `ph.eis.submission`, `ph.eis.log`, `ph.eis.tax.mapping`, `ph.eis.charge.mapping`).
- Once signed, `ph.eis.document` freezes all identity, payload, hash, signature, and monetary fields in `write()`, blocks `unlink()` for all users (including superuser), and blocks `button_draft`, `button_cancel`, and `unlink` on the linked `account.move`.
- Production mode activation requires EIS Administrator role, PTI, EIS Cert, PTT, production host, credentials, a passing connection test, and an explicit confirmation checkbox; who enabled it and when are recorded.

## 5. Philippine Data Privacy Act (RA 10173)

- Only fields required by BIR Annex B (CAS v2.2) are collected and transmitted.
- Bulk JSON/CSV exports are restricted to EIS Managers/Administrators and logged to `ph.eis.log`.

## 6. Remaining Operational Risks (Customer Responsibilities)

- **Host & Backup Security:** Anyone with root access to the Odoo server or unencrypted access to key backups can access the RSA signing private key. Restrict OS access and encrypt backups.
- **Database Superuser / Raw SQL:** ORM-level immutability protects against all Odoo API/UI modifications, but PostgreSQL superuser SQL access can bypass Odoo's ORM; restrict direct DB access.
- **Callback Exposure:** The optional `PUT /ph_eis/callback/result` endpoint is disabled by default. If enabled, restrict ingress at the reverse proxy/firewall to official BIR EIS IP ranges.
