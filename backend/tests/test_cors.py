from app import FRONTEND_ORIGIN


def test_api_cors_allows_only_the_configured_frontend_origin(client):
    allowed = client.get(
        "/api/health", headers={"Origin": FRONTEND_ORIGIN}
    )
    denied = client.get(
        "/api/health", headers={"Origin": "https://untrusted.example"}
    )

    assert allowed.headers["Access-Control-Allow-Origin"] == FRONTEND_ORIGIN
    assert "Access-Control-Allow-Credentials" not in allowed.headers
    assert "Access-Control-Allow-Origin" not in denied.headers
