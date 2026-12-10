
"""Production registry integration: POST /screen with safe billing and idempotency."""

import logging
import os
import re
import threading
import time
import uuid
from datetime import datetime

import httpx
from fastapi import FastAPI, Header
from pydantic import BaseModel
from common.envelope import envelope

PROVIDER_URL = os.environ.get("PROVIDER_URL", "http://127.0.0.1:9000")
PRICE_PER_CHECK = 6.00

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s"
)
log = logging.getLogger("regcheck")

app = FastAPI(title="Registry check service v2")
http = httpx.Client(timeout=45)

LEDGER = []
RESULT_CACHE = {}
IN_FLIGHT = {}
STATE_LOCK = threading.Lock()

REG_PATTERN = re.compile(
    r"^[0-9]{2}[A-Z]{4}[0-9]{4}[A-Z]{2}[0-9]{3}$"
)


class CheckRequest(BaseModel):
    registration_number: str
    director_name: str | None = None


def book_charge(org_id, submission_id):
    with STATE_LOCK:
        LEDGER.append({
            "org_id": org_id,
            "submission_id": submission_id,
            "amount": PRICE_PER_CHECK
        })

    log.info(
        "charge_booked org=%s submission_id=%s amount=%.2f",
        org_id, submission_id, PRICE_PER_CHECK
    )


def normalise_date(value):
    if not isinstance(value, str):
        return None

    for fmt in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).strftime("%d/%m/%Y")
        except ValueError:
            pass

    return None


def process_request(registration_number, org_id, submission_id):
    started = time.monotonic()
    call_id = str(uuid.uuid4())

    try:
        resp = http.post(
            f"{PROVIDER_URL}/api/v3/entity/fetch",
            json={"brn": registration_number},
            headers={"X-Call-Id": call_id}
        )

        elapsed = int((time.monotonic() - started) * 1000)

        log.info(
            "source_reply http=%s elapsed_ms=%d",
            resp.status_code, elapsed
        )

        # Provider rate limiting is billable according to its documentation.
        if resp.status_code == 429:
            try:
                body = resp.json()
            except ValueError:
                body = {}

            if body.get("code") == "E388":
                book_charge(org_id, submission_id)

                return {
                    "error_code": "REGISTRY_THROTTLED",
                    "message": "The registry is temporarily throttling requests.",
                    "data": None,
                    "billed": True
                }

            return {
                "error_code": "REGISTRY_THROTTLED",
                "message": "The registry is temporarily throttling requests.",
                "data": None,
                "billed": False
            }

        if resp.status_code == 503:
            return {
                "error_code": "REGISTRY_DOWN",
                "message": "The registry service is temporarily unavailable.",
                "data": None,
                "billed": False
            }

        if resp.status_code != 200:
            return {
                "error_code": "REGISTRY_FAILURE",
                "message": "The registry lookup could not be completed.",
                "data": None,
                "billed": False
            }

        body = resp.json()

        if not isinstance(body, dict):
            raise ValueError("Invalid provider response")

        state = body.get("state")

        if state == "FAILED":
            code = body.get("code")

            log.warning("provider_lookup_failed code=%s", code)

            if code == "E117":
                return {
                    "error_code": "MALFORMED_REQUEST",
                    "message": "The registration number was rejected.",
                    "data": None,
                    "billed": False
                }

            if code == "E388":
                book_charge(org_id, submission_id)

                return {
                    "error_code": "REGISTRY_THROTTLED",
                    "message": "The registry is temporarily throttling requests.",
                    "data": None,
                    "billed": True
                }

            # E214 is not a billable lookup.
            return {
                "error_code": "REGISTRY_FAILURE",
                "message": "The registry could not serve this entity.",
                "data": None,
                "billed": False
            }

        if state != "DONE":
            raise ValueError("Unexpected provider state")

        entity = body.get("entity")

        if entity is None:
            book_charge(org_id, submission_id)

            return {
                "error_code": "NO_MATCH",
                "message": "No company matches this registration number.",
                "data": None,
                "billed": True
            }

        if not isinstance(entity, dict):
            raise ValueError("Invalid entity response")

        # Support both provider response formats.
        entity_name = (
            entity.get("EntityName") or entity.get("entity_name")
        )
        incorporated_on = (
            entity.get("IncorpDate") or entity.get("incorp_date")
        )
        entity_status = (
            entity.get("EntityStatus") or entity.get("entity_status")
        )

        if not all([entity_name, incorporated_on, entity_status]):
            raise ValueError("Missing entity fields")

        incorporated_on = normalise_date(incorporated_on)

        if incorporated_on is None:
            raise ValueError("Invalid incorporation date")

        # Charge only after a valid successful result.
        book_charge(org_id, submission_id)

        return {
            "error_code": None,
            "message": "Company found.",
            "data": {
                "registration_number": registration_number,
                "entity_name": entity_name,
                "incorporated_on": incorporated_on,
                "entity_status": entity_status
            },
            "billed": True
        }

    except httpx.TimeoutException:
        log.error("registry_timeout")
        return {
            "error_code": "REGISTRY_TIMEOUT",
            "message": "The registry request timed out.",
            "data": None,
            "billed": False
        }

    except httpx.HTTPError as exc:
        log.error(
            "registry_http_error type=%s",
            type(exc).__name__
        )
        return {
            "error_code": "REGISTRY_FAILURE",
            "message": "The registry lookup could not be completed.",
            "data": None,
            "billed": False
        }

    except (ValueError, TypeError) as exc:
        log.error(
            "registry_response_error type=%s",
            type(exc).__name__
        )
        return {
            "error_code": "REGISTRY_FAILURE",
            "message": "The registry returned an invalid response.",
            "data": None,
            "billed": False
        }


@app.post("/screen")
def check(
    req: CheckRequest,
    x_org_id: str = Header(...),
    x_submission_id: str | None = Header(None)
):
    org_id = x_org_id.strip()

    if not org_id:
        return envelope(
            "MALFORMED_REQUEST",
            "Organization ID is required."
        )

    registration_number = req.registration_number.strip().upper()

    if not REG_PATTERN.fullmatch(registration_number):
        return envelope(
            "MALFORMED_REQUEST",
            "Invalid registration number."
        )

    submission_id = (
        x_submission_id.strip()
        if x_submission_id and x_submission_id.strip()
        else None
    )

    signature = (
        registration_number,
        req.director_name
    )

    log.info(
        "request_received org=%s submission_id=%s",
        org_id, submission_id
    )

    # Without a submission ID, process as a new lookup.
    if submission_id is None:
        result = process_request(
            registration_number, org_id, None
        )
        return envelope(**result)

    key = (org_id, submission_id)

    # Idempotency and concurrent request protection.
    while True:
        with STATE_LOCK:
            cached = RESULT_CACHE.get(key)

            if cached is not None:
                if cached["signature"] != signature:
                    return envelope(
                        "SUBMISSION_CONFLICT",
                        "Submission ID was already used with a different request."
                    )

                replay = dict(cached["result"])
                replay["billed"] = False

                return envelope(**replay, replayed=True)

            pending = IN_FLIGHT.get(key)

            if pending is not None:
                if pending["signature"] != signature:
                    return envelope(
                        "SUBMISSION_CONFLICT",
                        "Submission ID was already used with a different request."
                    )

                event = pending["event"]
                owner = False

            else:
                event = threading.Event()
                IN_FLIGHT[key] = {
                    "signature": signature,
                    "event": event
                }
                owner = True

        if owner:
            break

        event.wait()

    try:
        result = process_request(
            registration_number,
            org_id,
            submission_id
        )

        # Cache definitive responses to prevent duplicate processing.
        # Temporary upstream failures remain retryable.
        if result["error_code"] not in (
            "REGISTRY_FAILURE",
            "REGISTRY_DOWN",
            "REGISTRY_TIMEOUT"
        ):
            with STATE_LOCK:
                RESULT_CACHE[key] = {
                    "signature": signature,
                    "result": dict(result)
                }

        return envelope(**result)

    finally:
        with STATE_LOCK:
            current = IN_FLIGHT.pop(key, None)

            if current is not None:
                current["event"].set()


@app.get("/charge-log")
def charges(x_org_id: str = Header(...)):
    with STATE_LOCK:
        return [
            row.copy()
            for row in LEDGER
            if row["org_id"] == x_org_id
        ]
