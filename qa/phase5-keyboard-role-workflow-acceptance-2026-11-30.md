# Authenticated keyboard workflow replay — 2026-11-30

## Purpose

Run the latest HeapCare.Web authenticated keyboard workflow changes against the complete local integration topology: HeapCare API, Web, Keycloak, PostgreSQL and the observability services. This is a synthetic-data acceptance run, not a production, clinical or WCAG conformance certification.

## Exact Web change under test

- Web PR #134 merged as `17e6283b5ba5a165967d02d2cb2963b9d7ce4e61`; PR #135 merged as `c1d4fa77bd1f7a2ae954ce1f96ba5940d5255b8a`.
- Real-OIDC Playwright files: `e2e-real/real-keycloak-pkce.spec.ts` and `e2e-real/real-keycloak-authenticated-accessibility.spec.ts`.
- PR #134 adds keyboard cashier/PlatformOperator/PatientRegistrar/ClinicalUser/facility-role journeys. PR #135 adds keyboard HospitalAdmin invitation and custom-role lifecycle actions, and aligns the queue E2E with automatic queue loading.
- The Local full-stack workflow checks out Web `main` and records the exact SHA used. Do not infer that SHA from this document.

## Expected integrated browser coverage

The Local full-stack job provisions temporary Keycloak identities and synthetic records, then runs the real Authorization Code + PKCE browser suite on Chromium and the authenticated six-role accessibility baseline on Firefox and WebKit.

The updated Chromium PKCE journey must verify:

1. **PatientRegistrar cashier flow:** navigate to Billing with the keyboard, load the synthetic billable visit using Enter, open the settled receipt using Enter, reach Print receipt with Tab, verify `:focus-visible` and visible focus styling, print using Enter, and assert print-media isolation.
2. **FacilityViewer:** select the tenant/hospital where the persisted membership is read-only, open Facility hierarchy using the keyboard, and verify create/edit/delete controls are absent.
3. **FacilityManager:** open Facility hierarchy using the keyboard, verify permitted edit/create controls are visible, and verify delete controls are absent.
4. **PatientRegistrar OPD workflow:** keyboard-activate patient search, patient selection, available-slot selection, appointment confirmation, check-in, billable-visit loading, receipt opening, appointment-list loading and cancellation/confirmation.
5. **ClinicalUser identity confirmation:** use Space to toggle the required patient-identity confirmation checkbox; do not enter or sign new clinical content in this keyboard acceptance.
6. **PlatformOperator:** navigate to Tenant lifecycle with the keyboard, create a uniquely named synthetic tenant in Provisioning, then permanently close that same test tenant using the keyboard and verify the terminal Closed state.
7. **HospitalAdmin People & access:** navigate to Memberships with the keyboard; create, resend and revoke a synthetic invitation using Enter; verify the development hand-off and delivery status remain explicit and no email is claimed.
8. **HospitalAdmin custom roles:** create a custom role, toggle permissions with Space, edit/save, deactivate and reactivate it using Enter; preserve required reasons and verify each persisted lifecycle state.
9. **HospitalAdmin multi-role membership:** locate the synthetic FacilityManager membership, add a FacilityViewer assignment scoped to the selected hospital, verify the original assignment remains Active and the legacy editor is locked while two assignments exist, then revoke only the temporary FacilityViewer assignment with a reason and verify the original role remains Active.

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

**First replay — Web PR #134 only — passed 2026-11-30**

- Local run [#46369874759](https://github.com/HeapCare/HeapCare.Local/actions/runs/46369874759) passed both Local jobs: tooling validation and the full nine-service stack.
- Local checkout: PR merge ref `18e774c1a569837116c21b4cf2ce03171e1cdcf9` (PR head `c3b0f0bb8467121442783ece258dc0de6fe98818`).
- API main: `6b234ddb0cda5e1d14fbb761076c15c7ea79b257`.
- Web main: `17e6283b5ba5a165967d02d2cb2963b9d7ce4e61` (PR #134).
- Observability main: `84bc2ec84de9a1378ac376491d6f6e38dfdcabb6`.
- Nine-service readiness, API/OTel/Jaeger/Npgsql telemetry and persisted Keycloak tenant/membership authorization passed.
- PostgreSQL logical backup/isolated restore passed for 39 application tables with matching row counts.
- Chromium real-Keycloak Authorization Code + PKCE: **14 passed**.
- Firefox authenticated six-role accessibility baseline: **6 passed, 1 intentionally skipped** (the mutating role lifecycle flow is Chromium-only).
- WebKit authenticated six-role accessibility baseline: **6 passed, 1 intentionally skipped**.
- Docker/CI cleanup passed; temporary identities, secrets, containers, networks and volumes were removed.

**Second replay — Web PR #135 included — passed 2026-11-30**

- Local run [#46370997582](https://github.com/HeapCare/HeapCare.Local/actions/runs/46370997582) passed both jobs: tooling validation and the full nine-service stack/API telemetry verification.
- Local checkout: `9dc2a4b273e648b0b5270766bbda91ed912cf07c`.
- API main: `6b234ddb0cda5e1d14fbb761076c15c7ea79b257`.
- Web main: `c1d4fa77bd1f7a2ae954ce1f96ba5940d5255b8a` (PR #135).
- Observability main: `84bc2ec84de9a1378ac376491d6f6e38dfdcabb6`.
- Nine-service stack, API-to-Collector-to-Jaeger Npgsql tracing and request metrics passed.
- Real Keycloak-issued tokens for all five persisted tenant roles, server-derived permissions, hospital isolation, cross-tenant mutation denial, and membership revoke/reactivate passed.
- PostgreSQL logical backup and isolated restore passed for 39 application tables with matching row counts.
- Real Keycloak Authorization Code + PKCE Chromium suite: **14 passed**. This includes keyboard PatientRegistrar cashier receipt printing, OPD booking/check-in/cancellation, ClinicalUser identity confirmation, FacilityViewer/FacilityManager boundaries, PlatformOperator synthetic tenant creation/closure, and the PR #135 invitation/custom-role keyboard workflows.
- Authenticated six-role Firefox baseline: **6 passed, 1 intentionally skipped** (the mutation test is Chromium-only).
- Authenticated six-role WebKit baseline: **6 passed, 1 intentionally skipped**.
- CI diagnostics were skipped because no failures occurred. Nine-service stack, containers, network, volumes and CI-only credential files were cleaned up successfully.

**Third replay — Web PR #136 — pending**

Web PR #136 is merged as `9598294bb0737dd93691bf97370953a23f7a031e`. It adds a Chromium real-OIDC mutation journey that grants a temporary hospital-scoped FacilityViewer assignment to an existing synthetic FacilityManager membership, verifies both assignments remain active and the legacy editor is locked, then revokes only the added assignment with an audit reason. A new Local replay against Web main must validate this against real Keycloak and PostgreSQL and pass the infrastructure, telemetry, backup/restore, browser, accessibility and cleanup gates. Record exact checkout SHAs and results when complete.

**Acceptance boundary:** This proves synthetic integrated flows against the current local stack. It does not certify native assistive technology, full WCAG 2.2 AA, hospital pilot readiness, production disaster recovery or clinical safety. Manual Windows/macOS/Ubuntu, Edge/Safari, NVDA/JAWS/VoiceOver and contrast/zoom/reflow review remain open under Doc #201.
