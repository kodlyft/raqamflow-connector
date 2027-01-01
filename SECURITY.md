# Security Policy

RaqamFlow Connector runs inside your ERPNext site and accepts requests from RaqamFlow, so we take security issues in it seriously.

## Supported versions

| Connector | Frappe / ERPNext | Security fixes |
| --- | --- | --- |
| 1.0.x | 16.x | yes |
| older | any | no |

## Reporting a vulnerability

Please do not open a public issue for a security problem.

- Use GitHub's **Report a vulnerability** (Security tab, private advisory) on this repository, or
- email **hello@kodlyft.com** with the subject "Security: RaqamFlow Connector".

Include the connector version (`bench version`), the Frappe and ERPNext versions, the steps to reproduce, and what an attacker could do. Do not include real customer data, API secrets or access tokens; use a test site.

We will acknowledge the report within three working days, keep you informed while we investigate, and credit you in the release notes if you wish. Please give us reasonable time to release a fix before disclosing it.

## Scope

In scope: the connector's API (`raqamflow_connector.api.v1.*`), its request boundary for the integration user, access grants and sharing scopes, operation receipts and idempotency, and anything that could let RaqamFlow or another user read or write outside the granted company. Problems in Frappe or ERPNext themselves should be reported to Frappe: https://frappe.io/security
