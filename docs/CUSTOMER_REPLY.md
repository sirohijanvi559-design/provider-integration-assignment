Subject: Update on Ticket #5823 – Registry Check Failures and Billing

Hello,

Thank you for reporting these issues. We investigated the Thursday and Friday overnight failures using our service logs and application code.

We identified three main problems:

1. Our service could not correctly process certain valid registry responses, resulting in HTTP 500 errors.
2. Repeated customer retries were processed as new requests, causing duplicate charges.
3. During periods of service unavailability, our API returned HTTP 502 errors.

We reconciled Friday's batch and confirmed 44 charges: 35 charges from repeated requests and 9 from single attempts.

We are working on fixes for response handling, billing accuracy and duplicate request prevention.

For tonight's batch, please temporarily disable automatic retries for failed requests and share affected submission IDs with our support team for controlled reprocessing.

We are also reviewing the charges associated with unsuccessful checks.

We apologise for the inconvenience and appreciate your patience.

Regards,  
Support Engineering Team