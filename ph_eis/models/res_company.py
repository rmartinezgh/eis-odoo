# Part of ph_eis. See LICENSE file for full copyright and licensing details.

from datetime import datetime, timedelta
import os
from zoneinfo import ZoneInfo

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import config

from ..tools.compat import MANILA_TZ, parse_ph_tin_and_branch
from ..tools.crypto import EisCryptoError, decrypt_secret, encrypt_secret
from ..tools.eis_client import EisApiError, EisClient, EisNetworkError

# Official BIR EIS Certification Public Key (from EIS_Certification_Public_Key.txt)
DEFAULT_BIR_CERT_PUBLIC_KEY = (
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAgMbSxoPRLi4P98qbfdFvwYCEf6l2QcKHhyE+"
    "m7Fh8OSqKqQFWud0+SSqydzYZzQYZIQ0hwZ/Vvd6StsEY80O7XC6ELVZ052s91PjAlh38TSzmJGy8ZZU"
    "YLsg8S2DzKaCpQ0ZmvphYf0ZB8ZoOXBTVPpg4cGBVbMZLdTtnXYxSegXhog6XBsIkAXmAWHwzJ0t6x0N"
    "bMnsfbHvFlqtUrsbwBc4BD+0rO3lJHPbDO4HEiMmrlM/bD/hL4uKzXv3jeXCkDbQdYsZZgI7tglu2Al/"
    "jB8VdMDJRJjsQf0Z5Ye3FdOsqp1v3SF3ENns8F/0A8xrrB/SuKcwO7Rvm2fjogoqqwIDAQAB"
)


class ResCompany(models.Model):
    _inherit = "res.company"

    # --- Operating Mode & Seller Classification ---
    eis_mode = fields.Selection(
        selection=[
            ("disabled", "Disabled"),
            ("generate", "Generate Only (No BIR Transmission)"),
            ("sandbox", "Sandbox (EIS Certification Test)"),
            ("production", "Production (Live BIR EIS)"),
        ],
        string="EIS Operating Mode",
        default="disabled",
        required=True,
    )
    eis_seller_type = fields.Selection(
        selection=[
            ("0", "0 - VAT Registered"),
            ("1", "1 - Non-VAT Registered"),
            ("2", "2 - Registered Business Enterprise (RBE)"),
        ],
        string="EIS Seller Type",
        default="0",
    )
    eis_registered_name = fields.Char(
        string="BIR Registered Name",
        help="Exact registered name on BIR Form 2303. Defaults to Company Name if blank.",
    )
    eis_trade_name = fields.Char(
        string="Business / Trade Name",
        help="Trade name on BIR Form 2303. Falls back to Registered Name if blank.",
    )

    # --- Permits & Certification (RMC 98-2026) ---
    eis_pti_number = fields.Char(string="Permit to Issue (PTI) Number")
    eis_pti_date = fields.Date(string="PTI Approval Date")
    eis_ptu_number = fields.Char(
        string="PTU / ACCN Number",
        help="Permit to Use (PTU) or CAS Acknowledgement Certificate Control Number (PtuNum).",
    )
    eis_cert_number = fields.Char(
        string="Production EIS Cert Number",
        size=8,
        help="8-character EIS Certification Number issued by BIR after sandbox certification.",
    )
    eis_cert_date = fields.Date(string="EIS Certification Date")
    eis_ptt_number = fields.Char(string="Permit to Transmit (PTT) Number")
    eis_ptt_date = fields.Date(string="PTT Approval Date")

    # --- Sandbox Configuration (separate from Production) ---
    eis_sandbox_cert_number = fields.Char(
        string="Sandbox EIS Cert Number",
        size=8,
        help="8-character Test EIS Cert Number assigned in the BIR EIS Certification sandbox.",
    )
    eis_sandbox_app_id = fields.Char(string="Sandbox Application ID")
    eis_sandbox_user_id = fields.Char(string="Sandbox Portal User ID")
    eis_sandbox_key_id = fields.Char(string="Sandbox Key-Pair ID (kid)")
    eis_sandbox_host = fields.Char(
        string="Sandbox API Host",
        default="https://eis-cert.bir.gov.ph",
    )

    # --- Production Configuration (separate from Sandbox) ---
    eis_prod_app_id = fields.Char(string="Production Application ID")
    eis_prod_user_id = fields.Char(string="Production Portal User ID")
    eis_prod_key_id = fields.Char(string="Production Key-Pair ID (kid)")
    eis_prod_host = fields.Char(
        string="Production API Host",
        help="Provided by BIR via email after PTT approval. Leave blank until received.",
    )

    # --- Configurable API Paths & Public Key ---
    eis_path_auth = fields.Char(string="Auth API Path", default="/api/authentication")
    eis_path_invoices = fields.Char(string="Invoices API Path", default="/api/invoices")
    eis_path_result = fields.Char(
        string="Inquiry Result API Path",
        default="/api/invoice_result/{submitId}",
    )
    eis_bir_public_key = fields.Text(
        string="BIR EIS Public Key",
        default=DEFAULT_BIR_CERT_PUBLIC_KEY,
        help="RSA public key provided by BIR for Authentication API encryption.",
    )

    # --- Secret Storage Backend ---
    eis_secret_backend = fields.Selection(
        selection=[
            ("env", "Server Environment Variables (Default)"),
            ("conf", "Odoo Configuration File (odoo.conf)"),
            ("encrypted_db", "Encrypted Database Storage (External Master Key)"),
        ],
        string="Secret Storage Backend",
        default="env",
        required=True,
    )

    # Encrypted DB blobs (never plaintext; never shown in UI)
    eis_sandbox_password_enc = fields.Text(groups="ph_eis.group_ph_eis_admin", copy=False)
    eis_sandbox_app_secret_enc = fields.Text(groups="ph_eis.group_ph_eis_admin", copy=False)
    eis_sandbox_private_key_enc = fields.Text(groups="ph_eis.group_ph_eis_admin", copy=False)
    eis_sandbox_secrets_updated_at = fields.Datetime(readonly=True, copy=False)

    eis_prod_password_enc = fields.Text(groups="ph_eis.group_ph_eis_admin", copy=False)
    eis_prod_app_secret_enc = fields.Text(groups="ph_eis.group_ph_eis_admin", copy=False)
    eis_prod_private_key_enc = fields.Text(groups="ph_eis.group_ph_eis_admin", copy=False)
    eis_prod_secrets_updated_at = fields.Datetime(readonly=True, copy=False)

    # Session cache (encrypted at rest when master key available, wiped on neutralize)
    eis_auth_token_enc = fields.Text(groups="ph_eis.group_ph_eis_admin", copy=False)
    eis_session_key_enc = fields.Text(groups="ph_eis.group_ph_eis_admin", copy=False)
    eis_token_expiry = fields.Datetime(readonly=True, copy=False)

    # --- Operational Settings & BIR Open Question Toggles ---
    eis_timeout_seconds = fields.Integer(string="API Timeout (seconds)", default=30)
    eis_batch_size = fields.Integer(string="Batch Size (1-100)", default=50)
    eis_transmission_sla_days = fields.Integer(
        string="Transmission SLA (days)",
        default=3,
        help="Days from invoice date before an unsubmitted document is flagged overdue.",
    )
    eis_deduct_withhold_bus_pt = fields.Boolean(
        string="Deduct Withholding Percentage Tax from NetAmtPay",
        default=True,
        help="Open BIR question: deduct WithholdBusPT from NetAmtPay (default True).",
    )
    eis_allow_rbe_vat = fields.Boolean(
        string="Allow VAT on RBE Local Sales (Class 04)",
        default=False,
        help="Open BIR question: keep disabled until BIR confirms whether Class 04 may carry VAT.",
    )
    eis_callback_enabled = fields.Boolean(string="Enable Result Callback Endpoint", default=False)
    eis_fixed_ip_confirmed = fields.Boolean(string="Fixed Public IP Whitelisted with BIR", default=False)

    # --- Production Activation Audit ---
    eis_prod_confirm = fields.Boolean(
        string="Confirm Live Production Transmission",
        copy=False,
        help="Required confirmation checkbox before enabling Production mode.",
    )
    eis_prod_enabled_by = fields.Many2one("res.users", string="Production Enabled By", readonly=True, copy=False)
    eis_prod_enabled_at = fields.Datetime(string="Production Enabled At", readonly=True, copy=False)
    eis_last_connection_test_ok = fields.Boolean(string="Last Connection Test Passed", readonly=True, copy=False)
    eis_last_connection_test_at = fields.Datetime(string="Last Connection Test At", readonly=True, copy=False)

    # -------------------------------------------------------------------------
    # Constraints (RMC 110-2026 Single-TIN & Production Guardrail)
    # -------------------------------------------------------------------------

    @api.constrains("eis_batch_size")
    def _check_eis_batch_size(self):
        for company in self:
            if not (1 <= company.eis_batch_size <= 100):
                raise ValidationError(self.env._("EIS Batch Size must be between 1 and 100."))

    @api.constrains("eis_timeout_seconds")
    def _check_eis_timeout_seconds(self):
        for company in self:
            if company.eis_timeout_seconds < 5:
                raise ValidationError(self.env._("EIS API Timeout must be at least 5 seconds."))

    @api.constrains("eis_mode", "vat")
    def _check_eis_single_tin_per_database(self):
        """RMC 110-2026: Only one 9-digit legal entity TIN may activate EIS per database."""
        # sudo(): cross-company TIN uniqueness check across the whole database
        active_companies = self.sudo().search([("eis_mode", "!=", "disabled")])
        active_tins = {}
        for comp in active_companies:
            tin, _branch = parse_ph_tin_and_branch(comp.vat)
            if len(tin) != 9:
                raise ValidationError(
                    self.env._(
                        "Company '%(name)s' must have a valid 9-digit Philippine TIN before activating BIR EIS.",
                        name=comp.name,
                    )
                )
            active_tins.setdefault(tin, []).append(comp.name)

        if len(active_tins) > 1:
            details = ", ".join(f"TIN {tin} ({', '.join(names)})" for tin, names in active_tins.items())
            raise ValidationError(
                self.env._(
                    "RMC 110-2026 restriction: Only one legal entity (one 9-digit TIN) and its registered "
                    "branches may activate BIR EIS in a single Odoo database. Conflicting TINs: %(details)s.",
                    details=details,
                )
            )

    def write(self, vals):
        if vals.get("eis_mode") == "production":
            if not self.env.user.has_group("ph_eis.group_ph_eis_admin"):
                raise AccessError(self.env._("Only an EIS Administrator can enable Production mode."))
            for company in self:
                company._eis_validate_production_readiness(vals)
            vals = dict(vals)
            vals["eis_prod_enabled_by"] = self.env.user.id
            vals["eis_prod_enabled_at"] = fields.Datetime.now()
        return super().write(vals)

    def _eis_validate_production_readiness(self, incoming_vals):
        self.ensure_one()

        def _val(field_name):
            return incoming_vals[field_name] if field_name in incoming_vals else self[field_name]

        missing = []
        if not _val("eis_pti_number"):
            missing.append("Permit to Issue (PTI) Number")
        if not _val("eis_cert_number") or len((_val("eis_cert_number") or "").strip()) != 8:
            missing.append("8-character Production EIS Cert Number")
        if not _val("eis_ptt_number"):
            missing.append("Permit to Transmit (PTT) Number")
        if not _val("eis_prod_host"):
            missing.append("Production API Host")
        if not _val("eis_prod_app_id") or not _val("eis_prod_user_id") or not _val("eis_prod_key_id"):
            missing.append("Production Application ID, Portal User ID, and Key-Pair ID")
        if not self._eis_has_credentials("production"):
            missing.append("Production credentials (password, application secret, and private key)")
        if not _val("eis_last_connection_test_ok"):
            missing.append("A successful connection test")
        if not _val("eis_prod_confirm"):
            missing.append("The Production confirmation checkbox")

        if missing:
            raise ValidationError(
                self.env._(
                    "Cannot enable Production mode for '%(company)s'. Missing requirements:\n- %(items)s",
                    company=self.name,
                    items="\n- ".join(missing),
                )
            )

    # -------------------------------------------------------------------------
    # Secret Resolution Helpers (env -> conf -> encrypted_db)
    # -------------------------------------------------------------------------

    def _eis_get_master_key(self) -> str:
        return (os.environ.get("PH_EIS_MASTER_KEY") or config.get("ph_eis_master_key") or "").strip()

    def _eis_get_secret(self, secret_kind: str, env_type: str | None = None) -> str:
        """Retrieve a secret ('password', 'app_secret', 'private_key') for 'sandbox' or 'production'.

        Never logs or returns secrets to UI fields.
        """
        self.ensure_one()
        env_type = env_type or ("production" if self.eis_mode == "production" else "sandbox")
        prefix = "PROD" if env_type == "production" else "SANDBOX"
        key_upper = secret_kind.upper()

        if self.eis_secret_backend == "env":
            # Prefer company-specific env var, fallback to global
            val = (
                os.environ.get(f"PH_EIS_{self.id}_{prefix}_{key_upper}")
                or os.environ.get(f"PH_EIS_{prefix}_{key_upper}")
                or ""
            )
            return val.strip()

        if self.eis_secret_backend == "conf":
            prefix_l = prefix.lower()
            val = (
                config.get(f"ph_eis_{self.id}_{prefix_l}_{secret_kind}")
                or config.get(f"ph_eis_{prefix_l}_{secret_kind}")
                or ""
            )
            return val.strip()

        if self.eis_secret_backend == "encrypted_db":
            field_map = {
                ("sandbox", "password"): "eis_sandbox_password_enc",
                ("sandbox", "app_secret"): "eis_sandbox_app_secret_enc",
                ("sandbox", "private_key"): "eis_sandbox_private_key_enc",
                ("production", "password"): "eis_prod_password_enc",
                ("production", "app_secret"): "eis_prod_app_secret_enc",
                ("production", "private_key"): "eis_prod_private_key_enc",
            }
            fname = field_map[(env_type, secret_kind)]
            # sudo(): reading encrypted secret blob for server-side cryptographic operation
            enc_val = self.sudo()[fname]
            if not enc_val:
                return ""
            master_key = self._eis_get_master_key()
            return decrypt_secret(enc_val, master_key)

        return ""

    def _eis_set_encrypted_secret(self, secret_kind: str, plaintext: str, env_type: str):
        """Encrypt and store a secret in the database using the external master key."""
        self.ensure_one()
        if not self.env.user.has_group("ph_eis.group_ph_eis_admin"):
            raise AccessError(self.env._("Only an EIS Administrator can update EIS secrets."))
        master_key = self._eis_get_master_key()
        if not master_key:
            raise ValidationError(
                self.env._(
                    "PH_EIS_MASTER_KEY must be set in server environment variables or odoo.conf "
                    "to use Encrypted Database Storage."
                )
            )
        field_map = {
            ("sandbox", "password"): "eis_sandbox_password_enc",
            ("sandbox", "app_secret"): "eis_sandbox_app_secret_enc",
            ("sandbox", "private_key"): "eis_sandbox_private_key_enc",
            ("production", "password"): "eis_prod_password_enc",
            ("production", "app_secret"): "eis_prod_app_secret_enc",
            ("production", "private_key"): "eis_prod_private_key_enc",
        }
        ts_field = "eis_prod_secrets_updated_at" if env_type == "production" else "eis_sandbox_secrets_updated_at"
        enc = encrypt_secret(plaintext, master_key)
        self.write({field_map[(env_type, secret_kind)]: enc, ts_field: fields.Datetime.now()})

    def _eis_has_credentials(self, env_type: str) -> bool:
        self.ensure_one()
        try:
            return all(
                bool(self._eis_get_secret(kind, env_type))
                for kind in ("password", "app_secret", "private_key")
            )
        except EisCryptoError:
            return False

    def _eis_get_active_cert_number(self) -> str:
        self.ensure_one()
        if self.eis_mode == "sandbox":
            return (self.eis_sandbox_cert_number or "").strip()
        return (self.eis_cert_number or self.eis_sandbox_cert_number or "").strip()

    def _eis_get_active_key_id(self) -> str:
        self.ensure_one()
        if self.eis_mode == "production":
            return (self.eis_prod_key_id or "").strip()
        return (self.eis_sandbox_key_id or self.eis_prod_key_id or "").strip()

    def _eis_get_active_env_type(self) -> str:
        self.ensure_one()
        return "production" if self.eis_mode == "production" else "sandbox"

    # -------------------------------------------------------------------------
    # BIR EIS Client & Thread/Worker-Safe Token Session Management
    # -------------------------------------------------------------------------

    def _eis_get_client(self, env_type: str | None = None, session=None) -> EisClient:
        """Instantiate an EisClient configured for this company's target environment."""
        self.ensure_one()
        env_type = env_type or self._eis_get_active_env_type()
        is_prod = env_type == "production"
        host = (self.eis_prod_host if is_prod else self.eis_sandbox_host) or ""
        cert_no = (self.eis_cert_number if is_prod else self.eis_sandbox_cert_number) or ""
        app_id = (self.eis_prod_app_id if is_prod else self.eis_sandbox_app_id) or ""
        return EisClient(
            base_url=host,
            accreditation_id=cert_no,
            application_id=app_id,
            bir_public_key=self.eis_bir_public_key or DEFAULT_BIR_CERT_PUBLIC_KEY,
            path_auth=self.eis_path_auth or "/api/authentication",
            path_invoices=self.eis_path_invoices or "/api/invoices",
            path_result=self.eis_path_result or "/api/invoice_result/{submitId}",
            timeout_seconds=self.eis_timeout_seconds or 30,
            is_sandbox=not is_prod,
            session=session,
        )

    def _eis_session_cache_key(self, env_type: str) -> str:
        """Encryption key for cached authToken/sessionKey (never plaintext in DB)."""
        self.ensure_one()
        return self._eis_get_master_key() or self._eis_get_secret("app_secret", env_type)

    def _eis_parse_token_expiry_utc(self, expiry_str: str) -> datetime:
        """Parse BIR tokenExpiry ('yyyy-MM-ddThh:mm:ss' Manila time) into naive UTC datetime."""
        try:
            naive_manila = datetime.strptime(expiry_str.strip()[:19], "%Y-%m-%dT%H:%M:%S")
            aware_manila = naive_manila.replace(tzinfo=MANILA_TZ)
            return aware_manila.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
        except Exception:
            # Fallback: 6-hour lifetime per BIR API Guide
            return fields.Datetime.now() + timedelta(hours=6)

    def _eis_get_or_refresh_session(
        self,
        force_refresh: bool = False,
        client: EisClient | None = None,
        env_type: str | None = None,
    ) -> tuple[str, str]:
        """Return a valid (auth_token, session_key), refreshing under a DB row lock if needed.

        Acquires SELECT ... FOR UPDATE on res_company so concurrent Odoo workers never
        race to refresh the 6-hour BIR token at the same time.
        """
        self.ensure_one()
        env_type = env_type or self._eis_get_active_env_type()
        is_prod = env_type == "production"
        cache_key = self._eis_session_cache_key(env_type)

        # Row-level lock prevents simultaneous token refreshes across workers
        self.env.cr.execute("SELECT id FROM res_company WHERE id = %s FOR UPDATE", [self.id])
        self.invalidate_recordset(["eis_auth_token_enc", "eis_session_key_enc", "eis_token_expiry"])

        # Reuse cached token if at least 5 minutes remain before expiry
        now_utc = fields.Datetime.now()
        # sudo(): reading encrypted session token fields for API authentication
        comp_sudo = self.sudo()
        if (
            not force_refresh
            and comp_sudo.eis_auth_token_enc
            and comp_sudo.eis_session_key_enc
            and comp_sudo.eis_token_expiry
            and comp_sudo.eis_token_expiry > (now_utc + timedelta(minutes=5))
            and cache_key
        ):
            try:
                auth_token = decrypt_secret(comp_sudo.eis_auth_token_enc, cache_key)
                session_key = decrypt_secret(comp_sudo.eis_session_key_enc, cache_key)
                if auth_token and session_key:
                    return auth_token, session_key
            except EisCryptoError:
                pass  # Key rotated or corrupted; fall through to fresh authentication

        user_id = (self.eis_prod_user_id if is_prod else self.eis_sandbox_user_id) or ""
        password = self._eis_get_secret("password", env_type)
        app_secret = self._eis_get_secret("app_secret", env_type)
        if not user_id or not password or not app_secret:
            raise UserError(
                self.env._(
                    "Missing BIR EIS authentication credentials (User ID, Password, or Application Secret) "
                    "for %(env)s environment.",
                    env=env_type,
                )
            )

        eis_client = client or self._eis_get_client(env_type=env_type)
        Log = self.env["ph.eis.log"]
        try:
            auth_res = eis_client.authenticate(
                user_id=user_id,
                password=password,
                app_secret=app_secret,
                force_refresh=force_refresh,
            )
        except (EisApiError, EisNetworkError) as exc:
            err_code = exc.error_code if isinstance(exc, EisApiError) else "NET"
            http_status = exc.http_status if isinstance(exc, EisApiError) else 0
            Log.log_event(
                self,
                "auth",
                message=f"Authentication failed ({env_type}): {exc}",
                api_name="authentication",
                http_status=http_status,
                error_code=err_code,
                record=self,
            )
            raise

        expiry_utc = self._eis_parse_token_expiry_utc(auth_res.token_expiry)
        # sudo(): persisting encrypted session cache after successful authentication
        comp_sudo.write({
            "eis_auth_token_enc": encrypt_secret(auth_res.auth_token, cache_key) if cache_key else False,
            "eis_session_key_enc": encrypt_secret(auth_res.session_key, cache_key) if cache_key else False,
            "eis_token_expiry": expiry_utc,
        })
        Log.log_event(
            self,
            "auth",
            message=f"Authenticated with BIR EIS ({env_type}); token valid until {auth_res.token_expiry}.",
            api_name="authentication",
            http_status=auth_res.http_status,
            duration_ms=auth_res.duration_ms,
            record=self,
        )
        return auth_res.auth_token, auth_res.session_key

    def action_eis_test_connection(self, client: EisClient | None = None):
        """Test authentication against the configured BIR EIS environment."""
        self.ensure_one()
        if not self.env.user.has_group("ph_eis.group_ph_eis_admin"):
            raise AccessError(self.env._("Only an EIS Administrator can test the BIR EIS connection."))

        env_type = self._eis_get_active_env_type()
        try:
            self._eis_get_or_refresh_session(force_refresh=True, client=client, env_type=env_type)
        except (EisApiError, EisNetworkError, UserError) as exc:
            self.write({
                "eis_last_connection_test_ok": False,
                "eis_last_connection_test_at": fields.Datetime.now(),
            })
            raise UserError(self.env._("BIR EIS Connection Test Failed:\n%s", exc)) from exc

        self.write({
            "eis_last_connection_test_ok": True,
            "eis_last_connection_test_at": fields.Datetime.now(),
        })
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": self.env._("BIR EIS Connection Successful"),
                "message": self.env._("Successfully authenticated with BIR EIS (%(env)s).", env=env_type),
                "type": "success",
                "sticky": False,
            },
        }
