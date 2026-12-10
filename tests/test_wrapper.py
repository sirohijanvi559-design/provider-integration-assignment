
def test_wrapper_validate_happy_path(wrapper):
    headers = {"X-Org-Id": "org_demo"}

    response = wrapper.post(
        "/v1/validate",
        json={"registration_number": "27BRKN2014PC481"},
        headers=headers
    )

    assert response.status_code == 200

    body = response.json()

    assert body["error_code"] is None
    assert body["billed"] is True
    assert body["data"]["registration_number_masked"] == "27**********481"


def test_wrapper_billing(wrapper):
    headers = {"X-Org-Id": "org_demo"}

    wrapper.post(
        "/v1/validate",
        json={"registration_number": "27BRKN2014PC481"},
        headers=headers
    )

    response = wrapper.get(
        "/v1/billing",
        headers=headers
    )

    assert response.status_code == 200
    assert response.json()["total"] == "6.00"


def test_wrapper_replay(wrapper):
    headers = {
        "X-Org-Id": "org_demo",
        "X-Submission-Id": "SUB-1"
    }

    payload = {
        "registration_number": "27BRKN2014PC481"
    }

    first = wrapper.post(
        "/v1/validate",
        json=payload,
        headers=headers
    )

    second = wrapper.post(
        "/v1/validate",
        json=payload,
        headers=headers
    )

    assert first.json()["billed"] is True
    assert second.json()["billed"] is False
    assert second.json()["replayed"] is True

    billing = wrapper.get(
        "/v1/billing",
        headers={"X-Org-Id": "org_demo"}
    )

    assert billing.json()["total"] == "6.00"
import importlib
import time
import httpx


def test_provider_timeout(wrapper, monkeypatch):
    wrapper_app = importlib.import_module("wrapper.app")

    def fake_post(url, **kwargs):
        raise httpx.ReadTimeout("Provider timeout")

    monkeypatch.setattr(wrapper_app.http, "post", fake_post)

    response = wrapper.post(
        "/v1/validate",
        json={"registration_number": "27BRKN2014PC481"},
        headers={"X-Org-Id": "org_demo"}
    )

    assert response.status_code == 504
    assert response.json()["error_code"] == "REGISTRY_TIMEOUT"
    assert response.json()["billed"] is False


def test_provider_5xx_retry(wrapper, monkeypatch):
    wrapper_app = importlib.import_module("wrapper.app")

    original_post = wrapper_app.http.post
    attempts = {"count": 0}

    def fake_post(url, **kwargs):
        attempts["count"] += 1

        if attempts["count"] < 3:
            return httpx.Response(
                502,
                request=httpx.Request("POST", url)
            )

        return original_post(url, **kwargs)

    monkeypatch.setattr(wrapper_app.http, "post", fake_post)

    response = wrapper.post(
        "/v1/validate",
        json={"registration_number": "27BRKN2014PC481"},
        headers={"X-Org-Id": "org_demo"}
    )

    assert response.status_code == 200
    assert attempts["count"] == 3
    assert response.json()["billed"] is True


def test_circuit_breaker_open(wrapper):
    wrapper_app = importlib.import_module("wrapper.app")

    wrapper_app.breaker_failures = 3
    wrapper_app.breaker_open_until = time.monotonic() + 10

    response = wrapper.post(
        "/v1/validate",
        json={"registration_number": "27BRKN2014PC481"},
        headers={"X-Org-Id": "org_demo"}
    )

    assert response.status_code == 503
    assert response.json()["error_code"] == "REGISTRY_DOWN"
    assert response.json()["billed"] is False

    usage = wrapper_app.http.get("/_usage").json()
    assert usage["billable_calls"] == 0


def test_retry_does_not_duplicate_billing(wrapper, monkeypatch):
    wrapper_app = importlib.import_module("wrapper.app")

    original_post = wrapper_app.http.post
    attempts = {"count": 0}

    def fake_post(url, **kwargs):
        attempts["count"] += 1

        if attempts["count"] == 1:
            return httpx.Response(
                502,
                request=httpx.Request("POST", url)
            )

        return original_post(url, **kwargs)

    monkeypatch.setattr(wrapper_app.http, "post", fake_post)

    response = wrapper.post(
        "/v1/validate",
        json={"registration_number": "27BRKN2014PC481"},
        headers={"X-Org-Id": "org_demo"}
    )

    assert response.status_code == 200
    assert response.json()["billed"] is True

    usage = wrapper_app.http.get("/_usage").json()
    assert usage["billable_calls"] == 1

    billing = wrapper.get(
        "/v1/billing",
        headers={"X-Org-Id": "org_demo"}
    )

    assert billing.json()["total"] == "6.00"
    assert len(billing.json()["charges"]) == 1