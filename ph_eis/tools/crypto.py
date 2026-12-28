# Part of ph_eis. See LICENSE file for full copyright and licensing details.
"""Pure-Python cryptographic utilities for BIR EIS (using stdlib + cryptography only)."""

import base64
import hashlib
import hmac
import json
import secrets
import string

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes, padding as sym_padding, serialization
from cryptography.hazmat.primitives.asymmetric import padding as asym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

UNIQUE_ID_ALPHABET = string.ascii_uppercase + string.digits
AUTH_KEY_ALPHABET = string.ascii_letters + string.digits + "@#$%^&*()"
HEX_LOWER_ALPHABET = "0123456789abcdef"

# BIR 2048-bit RSA key with PKCS#1 v1.5 padding allows at most 245 bytes of plaintext
RSA_2048_PKCS1V15_MAX_BYTES = 245


class EisCryptoError(Exception):
    """Raised when a cryptographic operation or key format check fails."""


def sha256_hex(data: bytes) -> str:
    """Return lowercase hexadecimal SHA-256 digest."""
    return hashlib.sha256(data).hexdigest()


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    pad = "=" * ((4 - len(data) % 4) % 4)
    return base64.urlsafe_b64decode(data + pad)


def load_private_key(key_text: str):
    """Load an RSA private key from PEM or raw Base64 PKCS#8 DER string."""
    if not key_text or not key_text.strip():
        raise EisCryptoError("Private key is empty.")
    cleaned = key_text.strip()
    try:
        if "-----BEGIN" in cleaned:
            return serialization.load_pem_private_key(cleaned.encode("utf-8"), password=None)
        der = base64.b64decode("".join(cleaned.split()))
        return serialization.load_der_private_key(der, password=None)
    except Exception as exc:
        raise EisCryptoError(f"Unable to load RSA private key: {exc}") from exc


def load_public_key(key_text: str):
    """Load an RSA public key from PEM or raw Base64 X.509 SubjectPublicKeyInfo DER string."""
    if not key_text or not key_text.strip():
        raise EisCryptoError("Public key is empty.")
    cleaned = key_text.strip()
    try:
        if "-----BEGIN" in cleaned:
            return serialization.load_pem_public_key(cleaned.encode("utf-8"))
        der = base64.b64decode("".join(cleaned.split()))
        return serialization.load_der_public_key(der)
    except Exception as exc:
        raise EisCryptoError(f"Unable to load RSA public key: {exc}") from exc


def generate_eis_unique_id(issue_date_yyyymmdd: str, eis_cert_number: str) -> str:
    """Generate a 24-character BIR EisUniqueId: YYYYMMDD + 8-char cert + 8 random [A-Z0-9]."""
    if len(issue_date_yyyymmdd) != 8 or not issue_date_yyyymmdd.isdigit():
        raise EisCryptoError("Issue date must be 8 digits (YYYYMMDD).")
    cert = (eis_cert_number or "").strip()
    if len(cert) != 8:
        raise EisCryptoError("EIS Cert Number must be exactly 8 characters.")
    control = "".join(secrets.choice(UNIQUE_ID_ALPHABET) for _ in range(8))
    return f"{issue_date_yyyymmdd}{cert}{control}"


def generate_submit_id(eis_cert_number: str, date_yyyymmdd: str) -> str:
    """Generate BIR submitId: <8-char cert>-<YYYYMMDD>-<12 lowercase hex>."""
    cert = (eis_cert_number or "").strip()
    if len(cert) != 8:
        raise EisCryptoError("EIS Cert Number must be exactly 8 characters.")
    if len(date_yyyymmdd) != 8 or not date_yyyymmdd.isdigit():
        raise EisCryptoError("Submission date must be 8 digits (YYYYMMDD).")
    rand_hex = "".join(secrets.choice(HEX_LOWER_ALPHABET) for _ in range(12))
    return f"{cert}-{date_yyyymmdd}-{rand_hex}"


def generate_auth_key() -> str:
    """Generate a cryptographically random 32-character temporary AES-256 authKey."""
    return "".join(secrets.choice(AUTH_KEY_ALPHABET) for _ in range(32))


def sign_jws(payload_bytes: bytes, private_key_str: str, key_id: str) -> str:
    """Create a JWS Compact Serialization token (RS256) over exact payload_bytes."""
    if not key_id or not key_id.strip():
        raise EisCryptoError("EIS Key-pair ID (kid) is required for JWS signing.")
    private_key = load_private_key(private_key_str)
    header = {"alg": "RS256", "kid": key_id.strip()}
    header_bytes = json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    signing_input = f"{_b64url_encode(header_bytes)}.{_b64url_encode(payload_bytes)}"
    signature = private_key.sign(
        signing_input.encode("ascii"),
        asym_padding.PKCS1v15(),
        hashes.SHA256(),
    )
    return f"{signing_input}.{_b64url_encode(signature)}"


def verify_jws(jws_token: str, public_key_str: str) -> tuple[dict, bytes]:
    """Verify a JWS Compact Serialization token (RS256) and return (header_dict, payload_bytes)."""
    parts = jws_token.split(".")
    if len(parts) != 3:
        raise EisCryptoError("Invalid JWS compact serialization format.")
    header_b64, payload_b64, sig_b64 = parts
    try:
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
        payload_bytes = _b64url_decode(payload_b64)
        signature = _b64url_decode(sig_b64)
    except Exception as exc:
        raise EisCryptoError(f"Malformed JWS encoding: {exc}") from exc

    if header.get("alg") != "RS256":
        raise EisCryptoError(f"Unsupported JWS alg: {header.get('alg')}")

    public_key = load_public_key(public_key_str)
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    try:
        public_key.verify(
            signature,
            signing_input,
            asym_padding.PKCS1v15(),
            hashes.SHA256(),
        )
    except Exception as exc:
        raise EisCryptoError(f"JWS signature verification failed: {exc}") from exc
    return header, payload_bytes


def hmac_signature(secret_key: str, datetime_str: str, http_method: str, path: str) -> str:
    """Compute BIR EIS Authorization header value: 'Bearer ' + Base64(HMAC-SHA256)."""
    message = f"{datetime_str}{http_method.upper()}{path}".encode("utf-8")
    digest = hmac.new(secret_key.encode("utf-8"), message, hashlib.sha256).digest()
    return "Bearer " + base64.b64encode(digest).decode("ascii")


def rsa_encrypt(plaintext: str, public_key_str: str) -> str:
    """Encrypt UTF-8 plaintext with BIR RSA public key (PKCS#1 v1.5) and return Base64."""
    public_key = load_public_key(public_key_str)
    data_bytes = plaintext.encode("utf-8")
    max_bytes = (public_key.key_size // 8) - 11
    if len(data_bytes) > max_bytes:
        raise EisCryptoError(
            f"Authentication payload is {len(data_bytes)} bytes, exceeding the {max_bytes}-byte "
            f"RSA PKCS#1 v1.5 limit. Shorten the portal User ID or Password."
        )
    ciphertext = public_key.encrypt(data_bytes, asym_padding.PKCS1v15())
    return base64.b64encode(ciphertext).decode("ascii")


def aes_encrypt(plaintext: str, secret_key: str) -> str:
    """AES-256-CBC with PKCS7 padding, using first 16 bytes of key as IV (BIR EIS protocol)."""
    key_bytes = secret_key.encode("utf-8")
    if len(key_bytes) != 32:
        raise EisCryptoError(f"AES-256 key must be exactly 32 bytes (got {len(key_bytes)}).")
    iv = key_bytes[:16]
    padder = sym_padding.PKCS7(128).padder()
    padded = padder.update(plaintext.encode("utf-8")) + padder.finalize()
    cipher = Cipher(algorithms.AES(key_bytes), modes.CBC(iv))
    encryptor = cipher.encryptor()
    encrypted = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(encrypted).decode("ascii")


def aes_decrypt(ciphertext_b64: str, secret_key: str) -> str:
    """Decrypt Base64 AES-256-CBC (PKCS7, IV = first 16 bytes of key) into UTF-8 string."""
    key_bytes = secret_key.encode("utf-8")
    if len(key_bytes) != 32:
        raise EisCryptoError(f"AES-256 key must be exactly 32 bytes (got {len(key_bytes)}).")
    iv = key_bytes[:16]
    try:
        raw = base64.b64decode(ciphertext_b64)
        cipher = Cipher(algorithms.AES(key_bytes), modes.CBC(iv))
        decryptor = cipher.decryptor()
        padded = decryptor.update(raw) + decryptor.finalize()
        unpadder = sym_padding.PKCS7(128).unpadder()
        plain_bytes = unpadder.update(padded) + unpadder.finalize()
        return plain_bytes.decode("utf-8")
    except Exception as exc:
        raise EisCryptoError(f"AES decryption failed: {exc}") from exc


def _derive_fernet(master_key: str) -> Fernet:
    if not master_key or not master_key.strip():
        raise EisCryptoError("Master key is required for encrypted database secret storage.")
    digest = hashlib.sha256(master_key.strip().encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(plaintext: str, master_key: str) -> str:
    """Encrypt a secret string for database storage using an external master key."""
    if not plaintext:
        return ""
    return _derive_fernet(master_key).encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(token: str, master_key: str) -> str:
    """Decrypt a secret stored in the database using the external master key."""
    if not token:
        return ""
    try:
        return _derive_fernet(master_key).decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise EisCryptoError(
            "Unable to decrypt stored secret. Verify PH_EIS_MASTER_KEY matches the key used to encrypt it."
        ) from exc
