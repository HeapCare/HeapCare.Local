# Appointment date-range search — Local integrated acceptance

## Purpose

Verify the merged appointment listing contract and UI against the complete local integration topology: HeapCare API, Web, Keycloak, PostgreSQL and the observability services. This is a synthetic-data acceptance run, not production, clinical or WCAG certification.

## Exact changes under test

- API PR #181 merged as f9a470d808d76258d688264f9a78130a9e838fb1.
- Web PR #147 merged as 2c59e6ba5831cc71b537970203a8d6727dadef11.
- Web PR #148 merged as 8176785c182007f65d23e0fca9965b8c8be8c45a.
- API accepts either the existing date=YYYY-MM-DD query or an inclusive fromDate=YYYY-MM-DD and toDate=YYYY-MM-DD range. It rejects incomplete, mixed, reversed and over-31-day ranges.
- An optional providerStaffId further narrows an already authorized department appointment list. It does not create a new provider-directory route or permission.
- Appointment list records return the time-zone identifier from their availability session. The UI displays each appointment in its own hospital-local time zone.
- Web keeps the availability-publication date separate from the appointment-search date range. The provider filter is only shown to users who already load the provider directory under existing permission behavior.
- The real-Keycloak PatientRegistrar browser journey was updated to use the From/To controls and assert the actual authenticated GET includes the exact local dates.

## Required integrated checks

1. Start the complete nine-service Compose stack and verify API/OTel/Jaeger/PostgreSQL readiness.
2. Obtain real Keycloak-issued OIDC Authorization Code + PKCE access tokens. Do not substitute mocked authentication for this Local acceptance.
3. Verify persisted tenant membership and selected hospital/department authorization remains effective for appointment search.
4. In the authenticated Chromium journey, open Appointment Management with the keyboard, select the synthetic department, enter a two-day inclusive local date range, and issue the list request using Enter.
5. Assert the actual API request contains the exact fromDate and toDate query values. Verify the synthetic booked appointment appears, patient identity remains absent, and the existing keyboard cancellation journey still works.
6. Run the full existing real-OIDC Chromium PKCE suite and the authenticated six-role Firefox and WebKit accessibility baselines. Record exact pass/skip counts; do not assume counts from earlier runs.
7. Run PostgreSQL logical backup and isolated restore, recording application table counts and matching row counts.
8. Verify isolated containers, network, volumes and CI-only credentials are cleaned up.

The API PR tests separately cover the 31-day bound, invalid range, provider filter, timezone metadata, backward compatibility for legacy date=, and department isolation. This Local replay proves the merged API and Web behavior work together under real Keycloak/PostgreSQL, not just isolated unit or API tests.

## Security and product boundaries

- Use synthetic Local CI tenants, identities, patients, provider profiles and appointments only.
- Appointment search remains constrained by the authenticated tenant membership, selected hospital and selected department and requires the existing appointment.read permission.
- Provider ID is a narrowing predicate only. The UI exposes provider selection only where the existing provider directory can already be read.
- Do not add patient name, MRN, DOB, diagnosis, prescription or clinical text to appointment search/results.
- Do not add cross-hospital or cross-department discovery, new role grants, clinical privileges or IPD permissions.
- Patient identity/ledger scope remains gated by HeapCare.Doc #254. No patient-wise billing ledger or identity search is accepted by this increment.
- Automated keyboard/browser assertions are regression evidence only. Native assistive-technology review, contrast, zoom/reflow and qualified WCAG 2.2 AA checks remain under Doc #201.

## Evidence record

**Passed — Local run [#46403782266](https://github.com/HeapCare/HeapCare.Local/actions/runs/46403782266), 2026-11-30. Both jobs succeeded:** Local tooling validation (13/13 steps) and the full nine-service Docker/API telemetry workflow (all 25 steps, including teardown).

Exact repository revisions checked out by the full-stack job:
- Local merge ref: 2f7982111cb7690c9e8190adeb76644593f62e88 (PR #61 head 6eaa25da8d1a32dc6369342bf23f316322262d8f; base a5c6b8081087079fafc0f9d4b5aee9d363cad3cf).
- API: f9a470d808d76258d688264f9a78130a9e838fb1.
- Web: 8176785c182007f65d23e0fca9965b8c8be8c45a.
- Observability: 84bc2ec84de9a1378ac376491d6f6e38dfdcabb6.

**Observed results**
- Nine-service Compose stack: all dependencies and applications reached readiness.
- Observability: API request traces reached Jaeger with a PostgreSQL/Npgsql span; ASP.NET Core request metrics reached the Collector pipeline.
- Real Keycloak identities: issuer/audience validation and persisted tenant/membership workflows passed.
- PostgreSQL logical backup and isolated restore: **39 application tables restored with matching row counts**.
- Chromium real-Keycloak Authorization Code + PKCE: **15 passed**. The PatientRegistrar keyboard journey selected a Department, filled From/To local dates, asserted the actual authenticated GET had the expected fromDate and toDate query values, located the synthetic booked appointment without exposing patient identity, and completed the existing keyboard cancellation workflow.
- Firefox authenticated six-role accessibility baseline: **6 passed**.
- WebKit authenticated six-role accessibility baseline: **6 passed**.
- Cleanup: isolated containers, network, volumes and CI-only secrets were removed successfully. No failure diagnostics were required.

The API unit/integration and migration checks were independently green on API #181 (292 PostgreSQL-backed integration tests in Docker Verification). Web #147/#148 unit tests, production build, Chromium E2E, real-OIDC suite discovery, Firefox/WebKit smoke and Docker/CSP smoke were green before merge.
Expected merged main revisions at PR creation:
- Local: a5c6b8081087079fafc0f9d4b5aee9d363cad3cf
- API: f9a470d808d76258d688264f9a78130a9e838fb1
- Web: 8176785c182007f65d23e0fca9965b8c8be8c45a
- Observability: 84bc2ec84de9a1378ac376491d6f6e38dfdcabb6
