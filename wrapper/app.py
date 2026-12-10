
import os
import re
import uuid
import threading
import time

from datetime import datetime
from decimal import Decimal

import httpx

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from common.envelope import envelope


# --------------------------------------------------
# CONFIGURATION
# --------------------------------------------------

PROVIDER_URL = os.getenv(
    "PROVIDER_URL",
    "http://127.0.0.1:9000"
)

http = httpx.Client(timeout=3.5)

app = FastAPI(title="Company Validation Wrapper")

REG_PATTERN = re.compile(
    r"^[0-9]{2}[A-Z]{4}[0-9]{4}[A-Z]{2}[0-9]{3}$"
)

VALIDATION_COST = Decimal("6.00")

ATTEMPT_TIMEOUT = 3.5
TOTAL_BUDGET = 11.0
MAX_ATTEMPTS = 3

# Circuit breaker configuration
BREAKER_THRESHOLD = 3
BREAKER_COOLDOWN = 10.0


# --------------------------------------------------
# THREAD-SAFE STORAGE
# --------------------------------------------------

lock = threading.RLock()

submissions = {}
ledger = {}
submission_locks = {}

breaker_lock = threading.Lock()
breaker_failures = 0
breaker_open_until = 0.0


def get_submission_lock(key):
    with lock:
        if key not in submission_locks:
            submission_locks[key] = threading.Lock()

        return submission_locks[key]


# --------------------------------------------------
# CIRCUIT BREAKER
# --------------------------------------------------

def circuit_is_open():
    global breaker_open_until

    with breaker_lock:
        if breaker_open_until == 0:
            return False

        if time.monotonic() >= breaker_open_until:
            breaker_open_until = 0.0
            return False

        return True


def record_provider_failure():
    global breaker_failures
    global breaker_open_until

    with breaker_lock:
        breaker_failures += 1

        if breaker_failures >= BREAKER_THRESHOLD:
            breaker_open_until = (
                time.monotonic() + BREAKER_COOLDOWN
            )


def record_provider_success():
    global breaker_failures
    global breaker_open_until

    with breaker_lock:
        breaker_failures = 0
        breaker_open_until = 0.0


# --------------------------------------------------
# HELPER FUNCTIONS
# --------------------------------------------------

def mask_registration_number(number):
    return number[:2] + "*" * 10 + number[-3:]


def normalize_body(body):
    normalized = dict(body)

    normalized["registration_number"] = (
        body["registration_number"].strip().upper()
    )

    return normalized


def format_date(value):
    if not isinstance(value, str):
        raise ValueError("Invalid incorporation date")

    try:
        return datetime.strptime(
            value, "%d/%m/%Y"
        ).strftime("%Y-%m-%d")

    except ValueError:
        return datetime.strptime(
            value, "%Y-%m-%d"
        ).strftime("%Y-%m-%d")


# --------------------------------------------------
# PROVIDER INTEGRATION
# TIMEOUT + RETRY + CIRCUIT BREAKER
# --------------------------------------------------

def get_provider_result(number):

    if circuit_is_open():
        return "REGISTRY_DOWN", None

    start_time = time.monotonic()

    for attempt in range(MAX_ATTEMPTS):

        remaining = TOTAL_BUDGET - (
            time.monotonic() - start_time
        )

        if remaining <= 0:
            return "REGISTRY_TIMEOUT", None

        timeout = min(
            ATTEMPT_TIMEOUT,
            remaining
        )

        call_id = str(uuid.uuid4())

        try:

            response = http.post(
                f"{PROVIDER_URL}/api/v3/entity/fetch",

                json={
                    "brn": number
                },

                headers={
                    "X-Call-Id": call_id
                },

                timeout=timeout
            )

        except httpx.TimeoutException:
            # The provider may already have billed.
            # Never retry an ambiguous timeout.

            return "REGISTRY_TIMEOUT", None

        except httpx.RequestError:
            # The request delivery is uncertain.
            # Avoid a potentially duplicate billable lookup.

            return "REGISTRY_FAILURE", None

        # Throttled requests are billable.
        # Never retry them.

        if response.status_code == 429:
            return "REGISTRY_THROTTLED", None

        # Retry provider 5xx errors.
        # In the supplied mock, outage/flaky responses
        # happen before a billable lookup is recorded.

        if response.status_code >= 500:

            if attempt == MAX_ATTEMPTS - 1:
                record_provider_failure()
                return "REGISTRY_FAILURE", None

            delay = 0.2 * (attempt + 1)

            remaining = TOTAL_BUDGET - (
                time.monotonic() - start_time
            )

            if remaining <= delay:
                record_provider_failure()
                return "REGISTRY_TIMEOUT", None

            time.sleep(delay)
            continue

        if response.status_code != 200:
            return "REGISTRY_FAILURE", None

        try:
            result = response.json()

        except ValueError:
            return "REGISTRY_FAILURE", None

        if not isinstance(result, dict):
            return "REGISTRY_FAILURE", None

        if result.get("state") == "FAILED":

            code = result.get("code")

            if code == "E117":
                record_provider_success()
                return "MALFORMED_REQUEST", None

            if code == "E388":
                return "REGISTRY_THROTTLED", None

            record_provider_success()
            return "REGISTRY_FAILURE", None

        if result.get("state") != "DONE":
            return "REGISTRY_FAILURE", None

        record_provider_success()

        entity = result.get("entity")

        if entity is None:
            return "NO_MATCH", None

        if not isinstance(entity, dict):
            return "REGISTRY_FAILURE", None

        try:

            entity_name = (
                entity.get("EntityName")
                or entity.get("entity_name")
            )

            incorporated_on = (
                entity.get("IncorpDate")
                or entity.get("incorp_date")
            )

            entity_status = (
                entity.get("EntityStatus")
                or entity.get("entity_status")
            )

            if not all([
                entity_name,
                incorporated_on,
                entity_status
            ]):
                return "REGISTRY_FAILURE", None

            data = {

                "registration_number_masked":
                    mask_registration_number(number),

                "entity_name": entity_name,

                "incorporated_on":
                    format_date(incorporated_on),

                "entity_status": entity_status

            }

            return None, data

        except (ValueError, TypeError):
            return "REGISTRY_FAILURE", None

    return "REGISTRY_FAILURE", None


# --------------------------------------------------
# VALIDATE REQUEST BODY
# --------------------------------------------------

def validate_request_body(body):

    if not isinstance(body, dict):
        return None

    number = body.get("registration_number")

    if not isinstance(number, str):
        return None

    if "purpose" in body:

        if not isinstance(body["purpose"], str):
            return None

    normalized = normalize_body(body)

    if not REG_PATTERN.fullmatch(
        normalized["registration_number"]
    ):
        return None

    return normalized


# --------------------------------------------------
# MAIN VALIDATION ENDPOINT
# --------------------------------------------------

@app.post("/v1/validate")
async def validate(request: Request):

    org_id = request.headers.get("X-Org-Id")

    submission_id = request.headers.get(
        "X-Submission-Id"
    )

    if not org_id:

        return envelope(
            "MALFORMED_REQUEST",
            "X-Org-Id header is required.",
            billed=False
        )

    try:
        body = await request.json()

    except Exception:

        return envelope(
            "MALFORMED_REQUEST",
            "Invalid JSON request body.",
            billed=False
        )

    normalized = validate_request_body(body)

    if normalized is None:

        return envelope(
            "MALFORMED_REQUEST",
            "Invalid registration number or request body.",
            billed=False
        )

    number = normalized["registration_number"]

    submission_key = None

    if submission_id:
        submission_key = (
            org_id,
            submission_id
        )

    if submission_key:

        request_lock = get_submission_lock(
            submission_key
        )

        with request_lock:

            with lock:

                previous = submissions.get(
                    submission_key
                )

            if previous is not None:

                if previous["body"] != normalized:

                    return envelope(
                        "SUBMISSION_CONFLICT",
                        "Submission ID already used with a different body.",
                        billed=False
                    )

                return envelope(
                    previous["error_code"],
                    previous["message"],
                    previous["data"],
                    billed=False,
                    replayed=True
                )

            return process_validation(
                org_id,
                submission_id,
                submission_key,
                normalized,
                number
            )

    return process_validation(
        org_id,
        submission_id,
        None,
        normalized,
        number
    )


# --------------------------------------------------
# PROCESS VALIDATION AND BILLING
# --------------------------------------------------

def process_validation(
    org_id,
    submission_id,
    submission_key,
    normalized,
    number
):

    error_code, data = get_provider_result(number)

    messages = {

        None:
            "Company validation successful.",

        "NO_MATCH":
            "No company found for this registration number.",

        "MALFORMED_REQUEST":
            "Provider rejected the registration number.",

        "REGISTRY_THROTTLED":
            "Registry request limit exceeded.",

        "REGISTRY_FAILURE":
            "Registry service failed.",

        "REGISTRY_TIMEOUT":
            "Registry request timed out.",

        "REGISTRY_DOWN":
            "Registry service is temporarily unavailable."

    }

    message = messages.get(
        error_code,
        "Registry error."
    )

    if error_code in (None, "NO_MATCH"):

        with lock:

            org_ledger = ledger.setdefault(
                org_id,
                {
                    "total": Decimal("0.00"),
                    "charges": []
                }
            )

            org_ledger["total"] += VALIDATION_COST

            org_ledger["charges"].append({

                "submission_id": submission_id,

                "error_code": error_code,

                "amount": "6.00"

            })

            if submission_key:

                submissions[submission_key] = {

                    "body": normalized,

                    "error_code": error_code,

                    "message": message,

                    "data": data

                }

        return envelope(
            error_code,
            message,
            data,
            billed=True
        )

    return envelope(
        error_code,
        message,
        billed=False
    )


# --------------------------------------------------
# BILLING ENDPOINT
# --------------------------------------------------

@app.get("/v1/billing")
async def billing(request: Request):

    org_id = request.headers.get("X-Org-Id")

    if not org_id:

        return envelope(
            "MALFORMED_REQUEST",
            "X-Org-Id header is required.",
            billed=False
        )

    with lock:

        org_ledger = ledger.get(
            org_id,
            {
                "total": Decimal("0.00"),
                "charges": []
            }
        )

        return JSONResponse({

            "org_id": org_id,

            "currency": "INR",

            "total": format(
                org_ledger["total"],
                ".2f"
            ),

            "charges": list(
                org_ledger["charges"]
            )

        })
