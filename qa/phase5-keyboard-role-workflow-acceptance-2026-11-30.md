# Authenticated keyboard workflow replay — 2026-11-30

## Purpose

Run the latest HeapCare.Web authenticated keyboard workflow changes against the complete local integration topology: HeapCare API, Web, Keycloak, PostgreSQL and the observability services. This is a synthetic-data acceptance run, not a production, clinical or WCAG conformance certification.

## Exact Web change under test

- Web PR #134 merged as `17e6283b5ba5a165967d02d2cb2963b9d7ce4e61`.
- Real-OIDC Playwright file: `e2e-real/real-keycloak-pkce.spec.ts`.
- Web CI validated unit tests, production build, Chromium E2E, real-OIDC suite discovery, Firefox/WebKit accessibility smoke, Docker build/smoke and cleanup.
- The Local full-stack workflow must check out Web `main` and record the exact checked-out SHA. Do not infer that SHA from this document.

## Expected integrated browser coverage

The Local full-stack job provisions temporary Keycloak identities and synthetic records, then runs the real Authorization Code + PKCE browser suite on Chromium and the authenticated six-role accessibility baseline on Firefox and WebKit.

The updated Chromium PKCE journey must verify:

1. **PatientRegistrar cashier flow:** navigate to Billing with the keyboard, load the synthetic billable visit using Enter, open the settled receipt using Enter, reach Print receipt with Tab, verify `:focus-visible` and visible focus styling, print using Enter, and assert print-media isolation.
2. **FacilityViewer:** select the tenant/hospital where the persisted membership is read-only, open Facility hierarchy using the keyboard, and verify create/edit/delete controls are absent.
3. **FacilityManager:** open Facility hierarchy using the keyboard, verify permitted edit/create controls are visible, and verify delete controls are absent.
4. **PatientRegistrar OPD workflow:** keyboard-activate patient search, patient selection, available-slot selection, appointment confirmation, check-in, billable-visit loading, receipt opening, appointment-list loading and cancellation/confirmation.
5. **ClinicalUser identity confirmation:** use Space to toggle the required patient-identity confirmation checkbox; do not enter or sign new clinical content in this keyboard acceptance.
6. **PlatformOperator:** navigate to Tenant lifecycle with the keyboard, create a uniquely named synthetic tenant in Provisioning, then permanently close that same test tenant using the keyboard and verify the terminal Closed state.

The test does not provision a TenantAdmin, does not grant a clinical/IPD role, and does not change tenant or patient visibility. The platform tenant is created and closed entirely in the disposable CI database.

## Required evidence

Record the following from the completed Local workflow:

- Actions run URL/ID and exact conclusion for both Local jobs.
- Exact Local, API, Web and Observability checkout SHAs.
- Full nine-service Docker stack readiness and API telemetry result.
- Real-Keycloak identity and persisted tenant/membership result.
- Real OIDC Chromium PKCE result, including the new keyboard scenarios.
- Firefox and WebKit six-role accessibility baseline results.
- PostgreSQL logical backup/isolated restore table and row-count result.
- CI-only credential, container, volume and network cleanup result.

The Local workflow's real-OIDC browser step is the authoritative integrated execution. Web CI's OIDC suite-discovery check alone does not prove this workflow ran against Keycloak or PostgreSQL.

## Security and accessibility boundaries

- Use temporary CI identities and synthetic patients, appointments, invoices and receipts only.
- Do not retain passwords, bearer tokens, invitation secrets or patient payloads in evidence.
- Keep all existing API authorization and patient-identity boundaries unchanged.
- Automated keyboard/browser assertions are regression evidence only. Native Windows/macOS/Ubuntu testing, NVDA/JAWS/VoiceOver, full six-role manual keyboard completion, contrast measurements, 200%/400% reflow and qualified WCAG 2.2 AA review remain separate manual acceptance under HeapCare.Doc #201.
- A passing run is not hospital pilot approval or production authorization.

## Evidence record

**Status:** Awaiting the Local pull-request full-stack run against the merged Web PR #134. Append the exact run URL, checked-out SHAs and results only after both Local jobs complete.
