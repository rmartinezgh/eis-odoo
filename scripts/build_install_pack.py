"""Build a clean, deployment-ready Odoo 20 installation pack for ph_eis & ph_eis_discount."""

import hashlib
import pathlib
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
DIST_DIR = ROOT / "dist"
VERSION = "20.0.1.0.0"
ZIP_NAME = f"ph_eis_odoo20_v{VERSION}.zip"

EXCLUDED_PARTS = {"__pycache__", ".git", ".venv", "venv", "dist"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".pyd", ".log"}

DOC_FILES = [
    "README.md",
    "USER_GUIDE.md",
    "ADMIN_GUIDE.md",
    "CERTIFICATION_CHECKLIST.md",
    "SECURITY.md",
    "OPEN_QUESTIONS.md",
    "CHANGELOG.md",
]

ENV_EXAMPLE = """# BIR EIS Secret Environment Variables (Odoo 20 - ph_eis)
# Copy to a restricted file (chmod 600) or load via systemd EnvironmentFile=.
# NEVER commit real secrets to source control.

# --- Sandbox (BIR EIS Certification Testing) ---
PH_EIS_SANDBOX_PASSWORD=replace_with_sandbox_portal_password
PH_EIS_SANDBOX_APP_SECRET=replace_with_sandbox_application_secret
PH_EIS_SANDBOX_PRIVATE_KEY="-----BEGIN PRIVATE KEY-----\\n...\\n-----END PRIVATE KEY-----"

# --- Production (Only after BIR PTT Approval) ---
PH_EIS_PROD_PASSWORD=replace_with_production_portal_password
PH_EIS_PROD_APP_SECRET=replace_with_production_application_secret
PH_EIS_PROD_PRIVATE_KEY="-----BEGIN PRIVATE KEY-----\\n...\\n-----END PRIVATE KEY-----"

# --- Optional: Only required if using 'Encrypted Database Storage' backend ---
# PH_EIS_MASTER_KEY=replace_with_long_random_master_key_kept_outside_db
"""

ODOO_CONF_EXAMPLE = """# Optional odoo.conf snippet (only if Secret Storage Backend = 'Odoo Configuration File')
# Ensure /etc/odoo/odoo.conf has permissions 0600 owned by the odoo service user.
[options]
addons_path = /opt/odoo/addons,/opt/odoo/custom_addons

# ph_eis_sandbox_password = ...
# ph_eis_sandbox_app_secret = ...
# ph_eis_sandbox_private_key = ...
# ph_eis_master_key = ...
"""

INSTALL_TXT = f"""====================================================================
Philippines BIR EIS E-Invoicing for Odoo 20 (v{VERSION})
Installation Pack — Quick Start
====================================================================

Contents of this archive:
  - ph_eis/                     Main Odoo 20 module (Community & Enterprise)
  - ph_eis_discount/            Auto-installed glue module for l10n_ph_invoice
  - docs/                       README, User Guide, Admin Guide, Checklist, Security
  - templates/                  Sample environment & odoo.conf secret templates

Requirements:
  - Odoo 20.0 (Community or Enterprise)
  - Python 3.12+ (uses only built-in 'requests' and 'cryptography')
  - PostgreSQL 16+ (Odoo 20 minimum requirement)
  - Official Odoo modules (auto-activated on install): 'account', 'l10n_ph', 'l10n_ph_invoice'

Installation Steps:
  IMPORTANT: Do NOT upload this ZIP using Odoo's "Apps -> Import Module" UI.
  "Import Module" only supports data-only modules and ignores Python code.
  This module requires self-hosted Odoo 20 (Community/Enterprise) or Odoo.sh.

  1. Extract 'ph_eis/' and 'ph_eis_discount/' into your Odoo 20 custom addons folder
     (the folder listed in your odoo.conf 'addons_path').
  2. Configure your Sandbox secrets using templates/ph_eis.env.example
     (recommended default: server environment variables).
  3. Restart the Odoo 20 server.
  4. In Odoo: enable Developer Mode -> Apps -> Update Apps List ->
     search 'ph_eis' -> click Install.
     (If 'l10n_ph_invoice' is installed, 'ph_eis_discount' installs automatically.)
  5. Open Accounting -> Configuration -> BIR EIS -> Dashboard & Setup Checklist
     and follow docs/CERTIFICATION_CHECKLIST.md.

Verify Automated Tests (on a clean test database with PostgreSQL 16+):
  odoo-bin -d ph_eis_test -i ph_eis,l10n_ph_invoice --test-tags /ph_eis,/ph_eis_discount --stop-after-init --without-demo

Notice:
  This software is licensed under OPL-1 for direct deployment on the taxpayer's
  own infrastructure. It is not a BIR-accredited third-party service provider
  platform; each taxpayer obtains their own PTI, EIS Certification, and PTT.
"""


def _should_include(path: pathlib.Path) -> bool:
    if any(part in EXCLUDED_PARTS for part in path.parts):
        return False
    if path.suffix.lower() in EXCLUDED_SUFFIXES:
        return False
    return path.is_file()


def build():
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = DIST_DIR / ZIP_NAME

    file_count = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for mod_name in ("ph_eis", "ph_eis_discount"):
            mod_dir = ROOT / mod_name
            for f in sorted(mod_dir.rglob("*")):
                if _should_include(f):
                    arcname = f.relative_to(ROOT).as_posix()
                    zf.write(f, arcname)
                    file_count += 1

        for doc in DOC_FILES:
            doc_path = ROOT / doc
            if doc_path.is_file():
                zf.write(doc_path, f"docs/{doc}")
                file_count += 1

        zf.writestr("templates/ph_eis.env.example", ENV_EXAMPLE.encode("utf-8"))
        zf.writestr("templates/odoo.conf.ph_eis.example", ODOO_CONF_EXAMPLE.encode("utf-8"))
        zf.writestr("INSTALL.txt", INSTALL_TXT.encode("utf-8"))
        file_count += 3

    sha256 = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    sha_path = DIST_DIR / f"{ZIP_NAME}.sha256"
    sha_path.write_text(f"{sha256}  {ZIP_NAME}\n", encoding="utf-8")

    size_kb = zip_path.stat().st_size / 1024.0
    print(f"PACK_BUILT: {zip_path}")
    print(f"FILES_PACKED: {file_count}")
    print(f"SIZE_KB: {size_kb:.1f}")
    print(f"SHA256: {sha256}")


if __name__ == "__main__":
    build()
