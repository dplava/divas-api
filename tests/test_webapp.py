import webapp


def test_version_endpoint_format(monkeypatch):
    #pipeline/wait_for_version.sh takes the fourth '"'-separated field of the response
    monkeypatch.setenv("BUILD_TAG", "build-20261118120000")
    resp = webapp.app.test_client().get("/version")
    assert resp.status_code == 200
    assert resp.get_data(as_text=True).split('"')[3] == "build-20261118120000"


def test_settings_environment_override(monkeypatch):
    import settings
    monkeypatch.setenv("DIVAS_BASE_ENDPOINT_URL", "https://example.org/oai")
    monkeypatch.setenv("DIVAS_REPOSITORIES", "alpha, beta")
    cfg = settings.load_config()
    assert cfg["base_endpoint_url"] == "https://example.org/oai"
    assert cfg["repositories"] == ["alpha", "beta"]
