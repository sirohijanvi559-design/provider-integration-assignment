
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
