"""Synthetic complete userinfo payloads; no Salesforce credentials."""


def userinfo_payload(
    org_id="00D000000000001AAA", user_id="005000000000001AAA", **overrides
):
    return {
        "user_id": user_id,
        "organization_id": org_id,
        "name": "Test User",
        "email": "test@example.com",
        "preferred_username": "test@example.com",
        "sub": f"https://login.example/id/{org_id}/{user_id}",
        "email_verified": True,
        "given_name": "Test",
        "family_name": "User",
        "zoneinfo": "UTC",
        "photos": {},
        "profile": "https://org.example/profile",
        "picture": "https://org.example/picture",
        "address": {},
        "urls": {},
        "active": True,
        "user_type": "STANDARD",
        "language": "en_US",
        "locale": "en_US",
        "utcOffset": 0,
        "updated_at": "2026-01-01T00:00:00Z",
        **overrides,
    }
