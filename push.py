"""Notifications on the phones of the guests, also while the page is closed (Web Push).

The browser gives a guest's page an address at its maker (Google, Apple, Mozilla or Microsoft). What is sent there is encrypted
for this one browser (RFC 8291) and signed with a key made on this computer (RFC 8292), so no account is needed."""

import base64
import json
import os
import time
from urllib.parse import urlsplit

import jwt
from aiohttp import ClientSession
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from music import ROOT

KEY_FILE = ROOT / ".push-key"
CONTACT = os.getenv("PUSH_CONTACT", "mailto:webpush@example.com")  # the services ask for one, it is not checked
SERVICES = ("fcm.googleapis.com", ".push.apple.com", ".push.services.mozilla.com", ".notify.windows.com")
LIFETIME = 180  # seconds a message may wait for a phone without a connection, later it would be no news


def pack(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unpack(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def raw(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def private_key() -> ec.EllipticCurvePrivateKey:
    """The key of this app. Without it, all guests would have to allow notifications again."""
    if not KEY_FILE.exists():
        key = ec.generate_private_key(ec.SECP256R1())
        KEY_FILE.touch(mode=0o600)
        KEY_FILE.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return serialization.load_pem_private_key(KEY_FILE.read_bytes(), None)


def public_key() -> str:
    return pack(raw(private_key().public_key()))


def checked(data: dict) -> dict | None:
    """A subscription as the browser made it, None if it is not one. Only real push services, so nobody can make us call others."""
    endpoint, keys = data.get("endpoint"), data.get("keys")
    if not isinstance(endpoint, str) or len(endpoint) > 1000 or not isinstance(keys, dict):
        return None
    try:
        url = urlsplit(endpoint)
        host, port = url.hostname or "", url.port
        point, auth = unpack(keys["p256dh"]), unpack(keys["auth"])
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    known = any(host == s or s[0] == "." and host.endswith(s) for s in SERVICES)
    if url.scheme != "https" or port not in (None, 443) or url.username or not known or len(auth) != 16:
        return None
    return {"endpoint": endpoint, "p256dh": pack(point), "auth": pack(auth)}


def encrypt(text: bytes, p256dh: str, auth: str, salt: bytes | None = None, own: ec.EllipticCurvePrivateKey | None = None) -> bytes:
    """The message as only this browser can read it."""
    salt, own = salt or os.urandom(16), own or ec.generate_private_key(ec.SECP256R1())
    theirs, mine = unpack(p256dh), raw(own.public_key())

    def derive(secret: bytes, salt: bytes, info: bytes, length: int) -> bytes:
        return HKDF(hashes.SHA256(), length, salt, info).derive(secret)

    shared = own.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), theirs))
    secret = derive(shared, unpack(auth), b"WebPush: info\0" + theirs + mine, 32)
    key, nonce = derive(secret, salt, b"Content-Encoding: aes128gcm\0", 16), derive(secret, salt, b"Content-Encoding: nonce\0", 12)
    return salt + (4096).to_bytes(4) + bytes([len(mine)]) + mine + AESGCM(key).encrypt(nonce, text + b"\2", None)


async def send(http: ClientSession, to: dict, message: dict) -> bool:
    """False if the browser no longer wants any."""
    url, key = urlsplit(to["endpoint"]), private_key()
    token = jwt.encode({"aud": f"https://{url.netloc}", "exp": int(time.time()) + 3600, "sub": CONTACT}, key, "ES256")
    headers = {
        "Authorization": f"vapid t={token}, k={pack(raw(key.public_key()))}",
        "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream", "TTL": str(LIFETIME), "Urgency": "high",
    }  # fmt: skip
    data = encrypt(json.dumps(message, ensure_ascii=False).encode(), to["p256dh"], to["auth"])
    async with http.post(to["endpoint"], data=data, headers=headers, allow_redirects=False) as r:
        if r.status in (404, 410):
            return False
        r.raise_for_status()
        return True
