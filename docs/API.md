\# API Documentation – Company Validation Wrapper



\## 1. Endpoint



POST `/v1/validate`



Validates a company registration number using the registry service.



\### Headers

\- `X-Org-Id` – Required.

\- `X-Submission-Id` – Optional. Used for idempotent customer requests.



\### Request



```json

{

&#x20; "registration\_number": "27BRKN2014PC481",

&#x20; "purpose": "vendor onboarding"

}

```



\## 2. Timeout Configuration



\- Single attempt timeout: 3.5 seconds.

\- Total request budget: 11 seconds.

\- Maximum attempts: 3.



\## 3. Retry Policy



\- Provider 5xx errors (502, 503, etc.) are retried.

\- Maximum 3 attempts.

\- Backoff delays: 0.2 seconds and 0.4 seconds.

\- Timeout errors are not retried because the provider may already have processed the request.

\- HTTP 429 responses are not retried because throttled requests are billable.

\- Other provider errors are returned without retry.



The supplied mock returns 5xx errors before performing a billable lookup. Therefore, retrying these responses does not duplicate provider billing in the mock.



\## 4. Circuit Breaker



\- Opens after 3 consecutive final provider 5xx failures.

\- Remains open for 10 seconds.

\- Requests during this period fail immediately.

\- Returns `REGISTRY\_DOWN` with HTTP 503.

\- A successful provider response resets the failure counter.



\## 5. Billing



\- Each successful validation costs INR 6.00.

\- `NO\_MATCH` responses are also billable.

\- Failed, throttled and timed-out requests are not charged to the customer.

\- Replayed successful submissions are not charged again.



\## 6. Error Codes



| Error code | HTTP status |

|---|---:|

| MALFORMED\_REQUEST | 400 |

| SUBMISSION\_CONFLICT | 409 |

| REGISTRY\_THROTTLED | 429 |

| REGISTRY\_TIMEOUT | 504 |

| REGISTRY\_DOWN | 503 |

| REGISTRY\_FAILURE | 502 |

| NO\_MATCH | 200 |



\## 7. Billing Endpoint



GET `/v1/billing`



Required header: `X-Org-Id`



Returns the organization's billing total and charge history.



\## 8. Provider Idempotency Limitation



The current wrapper generates a new `X-Call-Id` for every provider attempt. The supplied mock deduplicates requests using this header, but a new ID on each retry does not protect against duplicate provider billing if a retryable 5xx response occurs after billing.



The current retry safety relies on the supplied mock returning 5xx errors before billing.

