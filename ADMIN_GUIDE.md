# BIR EIS Administrator Guide

This guide covers server setup, credential storage, cryptographic key lifecycle, backups, optional callbacks, and database neutralization.

---

## 1. Secret Storage Configuration

`ph_eis` never stores plaintext passwords, Application Secret Keys, or RSA Private Keys in the database. Choose one of three backends in **Accounting → Settings → BIR EIS**:

### Option A: Server Environment Variables (Recommended Default)

Set environment variables on the Odoo service (sandbox and production are strictly separate):

```bash
# Sandbox
export PH_EIS_SANDBOX_PASSWORD="your-sandbox-portal-password"
export PH_EIS_SANDBOX_APP_SECRET="your-sandbox-app-secret"
export PH_EIS_SANDBOX_PRIVATE_KEY="$(cat /etc/odoo/secrets/bir_sandbox_private.pem)"

# Production
export PH_EIS_PROD_PASSWORD="your-prod-portal-password"
export PH_EIS_PROD_APP_SECRET="your-prod-app-secret"
export PH_EIS_PROD_PRIVATE_KEY="$(cat /etc/odoo/secrets/bir_prod_private.pem)"
```

For multi-branch setups where branches are separate `res.company` records sharing the same 9-digit TIN, you may optionally scope variables by company ID (`PH_EIS_<company_id>_SANDBOX_PASSWORD`, etc.).

### Option B: Odoo Configuration File (`odoo.conf`)

Add keys to `/etc/odoo/odoo.conf` (ensure file permissions are `0600` owned by `odoo`):

```ini
ph_eis_sandbox_password = ...
ph_eis_sandbox_app_secret = ...
ph_eis_sandbox_private_key = ...
```

### Option C: Encrypted Database Storage

1. Generate a strong external master key and set `PH_EIS_MASTER_KEY` in the server environment or `ph_eis_master_key` in `odoo.conf`. **Never store this master key inside the database.**
2. Secrets are encrypted with Fernet (AES-128-CBC + HMAC-SHA256) derived from `PH_EIS_MASTER_KEY`.

---

## 2. RSA Signing Key-Pair Protection & Rotation

> **WARNING — PROTECT YOUR SIGNING PRIVATE KEY & BACKUPS:** Your BIR RSA private key legally signs tax documents on behalf of your company. Store private keys in restricted server paths (`0400`/`0600`), encrypt all off-site backups, and restrict server shell access to authorized administrators.

### Rotating an Expiring Key-Pair (`E06` / `E13`)

1. Generate a new 2048-bit RSA key-pair and register the public key in the BIR EIS Certification Portal to obtain a new **Key-Pair ID (`kid`)**.
2. Update the private key in your server secrets (`PH_EIS_*_PRIVATE_KEY`) and restart Odoo.
3. Update the **Key-Pair ID (`kid`)** in **Accounting → Settings → BIR EIS**.
4. Previously signed documents remain intact and retain their original `key_pair_id` for audit verification.

---

## 3. Backups & 10-Year Retention

Philippine tax regulations require retaining electronic invoicing records (typically 10 years for BIR audit purposes).

- Regularly back up the PostgreSQL database and filestore (`ir.attachment`).
- Periodically run **Export EIS Records (JSON/CSV)** to archive immutable `.json` payloads, `.jws` signatures, and `manifest.csv` SHA-256 hashes in cold/WORM storage.

---

## 4. Database Copies & Neutralization (`neutralize.sql`)

When copying a production database to staging or test, run Odoo's neutralization (`odoo-bin neutralize -d <staging_db>`). `ph_eis/data/neutralize.sql` automatically:

- Resets `eis_mode` to `disabled` on all companies.
- Clears `eis_prod_host`, `eis_prod_confirm`, `eis_callback_enabled`, and all encrypted credentials and cached session tokens/keys.

---

## 5. Optional Callback Endpoint (`PUT /ph_eis/callback/result`)

By default, `ph_eis` uses scheduled polling (`BIR EIS: Poll Submission Processing Results`) and disables callbacks. If you opt into BIR push callbacks:

1. Expose `https://<your-domain>/ph_eis/callback/result` via your TLS-terminating reverse proxy (Nginx/HAProxy) allowing `PUT` requests from BIR IPs.
2. Enable **Enable Result Callback Endpoint** in **Accounting → Settings → BIR EIS**.
3. Register the URL in the BIR EIS Certification Portal.
4. Run the **7-Step Sandbox Certification Suite** to verify HMAC and 10-minute timestamp protection.

---

## 6. Scheduled Jobs & Clock Sync

- Keep the two cron jobs active:
  - **BIR EIS: Process Outbound Submission Queue** (default: every 5 minutes)
  - **BIR EIS: Poll Submission Processing Results** (default: every 5 minutes)
- Run `chrony` or `systemd-timesyncd` so server time stays within a few seconds of `Asia/Manila` NTP time.
