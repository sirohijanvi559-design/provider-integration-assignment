# Root Cause Analysis – Ticket #5823

## 1. Incident Summary

Sorrel Capital reported server errors during Thursday and Friday overnight batch processing. They also reported 44 charged checks for a batch containing 18 businesses.

Investigation of `support/service.log` and `service/app.py` identified multiple issues in the current service.

## 2. Root Causes

### Root Cause 1: Provider response field mismatch

The provider returns entity fields in two formats:

- PascalCase: `EntityName`, `IncorpDate`, `EntityStatus`
- snake_case: `entity_name`, `incorp_date`, `entity_status`

The service only accesses PascalCase fields.

In `service/app.py`, line 63 accesses `entity["EntityName"]`, causing a KeyError when the provider returns snake_case fields.

Evidence:
- Log lines 181–189: SRL-7430 receives HTTP 200 with snake_case fields, followed by KeyError and HTTP 500.
- The same failure repeats at lines 190–225.

Impact: Valid provider responses result in internal server errors.

### Root Cause 2: No request idempotency

The service does not prevent repeated requests with the same submission ID from being processed and charged again.

The customer retries failed requests up to four additional times. Each attempt is treated as a new request.

Evidence:
- Log lines 181–225: SRL-7430 has five attempts and five charges.
- Log lines 279–293: SRL-7442 has five attempts during provider outage.

Impact: Repeated requests cause duplicate charges when the provider returns a billable response.

### Root Cause 3: Incorrect billing for failed provider responses

The service charges customers even when the provider returns a FAILED response.

In `service/app.py`, the FAILED branch calls `source_fault(billed=True)`. Additionally, the `finally` block executes `book_charge()` regardless of the result.

Provider documentation specifies that E214 is not a billable lookup.

Evidence:
- Log lines 64–83: SRL-7332 receives E214 five times and gets charged INR 6.00 on every attempt.

Impact: Customers are charged for unsuccessful, non-billable lookups.

### Root Cause 4: Upstream service outages

The provider returns HTTP 503 during the overnight batch.

The service converts every non-200 provider response into HTTP 502 using `source_fault(billed=False)`.

Evidence:
- Log lines 31–44: SRL-7323 repeatedly receives provider HTTP 503.
- Log lines 279–293: SRL-7442 receives five consecutive provider HTTP 503 responses.

Impact: Customer requests fail during provider outages. Automatic retries increase request traffic but do not resolve the underlying outage.

## 3. Billing Reconciliation

Friday's batch contained 18 businesses.

| Category | Attempts | Charges |
|---|---:|---:|
| Seven requests with five attempts each | 35 | 35 |
| Nine requests with one attempt each | 9 | 9 |
| Two requests affected by provider outage | 10 | 0 |
| **Total** | **54** | **44** |

Each successful provider lookup was charged INR 6.00.

Total charges recorded: INR 264.00.

The excess charges are caused by repeated processing without idempotency.

## 4. Additional Logging Risk

The service currently logs full registration numbers, director names and raw provider response bodies.

This conflicts with the requirement to avoid logging sensitive business information and raw provider responses.

The logging statements should be changed to record safe identifiers and response metadata only.

## 5. Corrective Actions

1. Support both provider response field formats.
2. Implement idempotency using the organization ID and submission ID.
3. Charge only when the provider response is billable.
4. Handle provider outages without incorrectly reporting successful billing.
5. Avoid logging registration numbers, director names and raw provider responses.
6. Add regression tests for each identified issue.

## 6. Conclusion

The investigation found that the overnight failures were caused by provider outages and incompatible response-field handling.

Duplicate billing occurred because the service processed customer retries as independent requests. Incorrect billing for E214 responses was another issue identified in Thursday's logs.

There is no evidence in the supplied logs that scheduled maintenance caused these incidents.

The service requires fixes to response parsing, billing logic, idempotency and logging to prevent recurrence.