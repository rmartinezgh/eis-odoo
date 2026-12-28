-- Neutralize BIR EIS configuration on database copy / staging restore.
-- Disables EIS mode and erases all credentials, private keys, and session tokens.
UPDATE res_company
   SET eis_mode = 'disabled',
       eis_callback_enabled = false,
       eis_prod_host = NULL,
       eis_prod_confirm = false,
       eis_prod_enabled_by = NULL,
       eis_prod_enabled_at = NULL,
       eis_last_connection_test_ok = false,
       eis_last_connection_test_at = NULL,
       eis_sandbox_password_enc = NULL,
       eis_sandbox_app_secret_enc = NULL,
       eis_sandbox_private_key_enc = NULL,
       eis_prod_password_enc = NULL,
       eis_prod_app_secret_enc = NULL,
       eis_prod_private_key_enc = NULL,
       eis_auth_token_enc = NULL,
       eis_session_key_enc = NULL,
       eis_token_expiry = NULL;
