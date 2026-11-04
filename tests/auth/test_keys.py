"""Real RSA signing/decryption; no private key fixtures are committed."""

import builtins
from urllib.parse import parse_qs

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from sf_toolkit import lazy_login
from sf_toolkit.auth import load_private_key, public_key_auth_login


@pytest.fixture(scope="module", params=[2048, 4096])
def rsa_key(request):
    return rsa.generate_private_key(public_exponent=65537, key_size=request.param)


@pytest.mark.parametrize("encrypted", [False, True])
@pytest.mark.parametrize(
    "key_format",
    [serialization.PrivateFormat.PKCS8, serialization.PrivateFormat.OpenSSH],
)
def test_real_jwt_signing_with_pem_and_openssh(rsa_key, encrypted, key_format):
    passphrase = b"test-only-passphrase" if encrypted else None
    pem = rsa_key.private_bytes(
        serialization.Encoding.PEM,
        key_format,
        serialization.BestAvailableEncryption(passphrase)
        if encrypted
        else serialization.NoEncryption(),
    )
    login = public_key_auth_login(
        username="integration@example.com",
        consumer_key="app-key",
        private_key=pem,
        private_key_passphrase=passphrase,
        domain="example.my.salesforce.com",
    )
    request = next(login())
    assertion = parse_qs(request.content.decode())["assertion"][0]
    claims = jwt.decode(
        assertion,
        rsa_key.public_key(),
        algorithms=["RS256"],
        audience="https://example.my.salesforce.com",
    )
    assert claims["iss"] == "app-key"
    assert claims["sub"] == "integration@example.com"
    assert request.url.host == "example.my.salesforce.com"


def test_loaded_key_and_lazy_passphrase(rsa_key):
    assert load_private_key(rsa_key) is rsa_key
    pem = rsa_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(b"passphrase"),
    )
    login = lazy_login(
        username="user@example.com",
        consumer_key="app-key",
        private_key=pem.decode(),
        private_key_passphrase="passphrase",
    )
    assert next(login()).method == "POST"


def test_bad_passphrase_is_redacted(rsa_key):
    pem = rsa_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(b"real-passphrase"),
    )
    with pytest.raises(ValueError) as error:
        load_private_key(pem, "wrong-passphrase")
    assert "wrong-passphrase" not in str(error.value)
    assert "PRIVATE KEY" not in str(error.value)
    with pytest.raises(ValueError):
        load_private_key(rsa_key, "unnecessary")


@pytest.mark.parametrize(
    "material", [b"invalid-private-key", "invalid-private-key", 42]
)
def test_invalid_key(material):
    with pytest.raises(ValueError, match="Invalid RSA private key"):
        load_private_key(material)


def test_non_rsa_key_rejected():
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    with pytest.raises(ValueError, match="requires an RSA"):
        load_private_key(pem)


def test_small_rsa_key_rejected():
    key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    with pytest.raises(ValueError, match="at least 2048"):
        load_private_key(key)


def test_missing_optional_dependency_message(monkeypatch):
    original_import = builtins.__import__

    def no_crypto(name, *args, **kwargs):
        if name.startswith("cryptography"):
            raise ImportError("not installed")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_crypto)
    with pytest.raises(ImportError, match=r"sf-toolkit\[jwt\]"):
        load_private_key(b"secret-key-material")
