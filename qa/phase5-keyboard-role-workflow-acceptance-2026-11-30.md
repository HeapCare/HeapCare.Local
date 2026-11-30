# Authenticated keyboard workflow replay — 2026-11-30

## Purpose

Run the latest HeapCare.Web authenticated keyboard workflow changes against the complete local integration topology: HeapCare API, Web, Keycloak, PostgreSQL and the observability services. This is a synthetic-data acceptance run, not a production, clinical or WCAG conformance certification.

## Exact Web change under test

- Web PR #134 merged as `17e6283b5ba5a165967d02d2cb2963b9d7ce4e61`; PR #135 as `c1d4fa77bd1f7a2ae954ce1f96ba5940d5255b8a`; PR #136 as `9598294bb0737dd93691bf97370953a23f7a031e`; PR #138 as `0add589299c19cb405ac40ba281004fe50a4b9ab`; and PR #137 as `f11a381ab142cf4aab847b69dce890294e817ebf`.
- Real-OIDC Playwright files: `e2e-real/real-keycloak-pkce.spec.ts` and `e2e-real/real-keycloak-authenticated-accessibility.spec.ts`.
- PR #134 adds keyboard cashier/PlatformOperator/PatientRegistrar/ClinicalUser/facility-role journeys. PR #135 adds keyboard HospitalAdmin invitation and custom-role lifecycle actions and fixes the automatic queue-load test. PR #136 verifies independent scoped role assignment create/revoke. PR #138 fixes test synchronization by using the explicit membership Refresh action after navigation. PR #137 adds real-OIDC paid-invoice printing and a partially paid status/balance print scenario.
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
10. **PatientRegistrar invoice print:** in the real OIDC billing workflow, print the paid invoice backed by the API/PostgreSQL fixture using Enter, assert only the invoice is visible under print media and patient identity is absent, then print the receipt separately. The standalone Web browser suite separately validates a PartiallyPaid invoice with INR 200 paid/INR 300 balance and keyboard printing.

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

**Third replay — Web PR #136 — failed on test synchronization, not authorization — 2026-11-30**

- Local run [#46373565969](https://github.com/HeapCare/HeapCare.Local/actions/runs/46373565969) passed tooling validation, nine-service stack readiness, persisted Keycloak identity/multi-tenant checks and the 39-table PostgreSQL backup/restore.
- The Chromium real-OIDC suite passed **14 of 15 tests**. The new role-assignment test timed out waiting for the membership-list GET. The membership component is mounted with the authenticated shell even while its route is hidden, so its initial list request may finish before keyboard navigation. The test subscribed after that request. Existing role, invitation, OPD, PlatformOperator and cashier tests passed.
- Web PR #138 (`0add589299c19cb405ac40ba281004fe50a4b9ab`) fixes the synchronization by keyboard-activating the explicit membership Refresh action after navigation, then waiting for that deterministic GET. Its exact-head Web CI passed Chromium E2E, unit/build, Firefox/WebKit smoke, Docker/CSP smoke and cleanup.
- The Local failure's diagnostics and CI cleanup completed; no authorization denial or application permission change was observed.

**Fourth replay — Web PRs #136, #138 and #137 — failed on a test selector, not product behavior — 2026-11-30**

- Local run [#46375345702](https://github.com/HeapCare/HeapCare.Local/actions/runs/46375345702) passed the nine-service stack, Keycloak identities/persisted multi-tenant authorization, 39-table PostgreSQL backup/restore and CI cleanup.
- Chromium passed **14 of 15 tests**. The role-assignment test now triggered the memberships refresh and found the target FacilityManager membership, but timed out locating the scope editor control. Source review confirmed the component ID is prefixed by the membership ID (`assignment-create-{membershipId}-scope-type-0` and `assignment-create-{membershipId}-scope-hospital-0)); the test used IDs without that prefix. Existing application logic and permissions were not changed.
- Web PR #139 is open to correct those exact locators and assert the Hospital scope; its Web CI must pass before the next Local replay.
- The paid-invoice Local browser path remains in the same suite and must pass on the next replay.

**Fifth replay — Web PR #139 locator correction — failed on test selector, not product behavior — 2026-11-30**

- Web PR #139 is merged as `a9a192060549b80fd5fcf7d860808f76c452c90b` after passing full Web CI.
- The preceding Local run [#46375345702](https://github.com/HeapCare/HeapCare.Local/actions/runs/46375345702) again passed the nine-service stack, persisted Keycloak/multi-tenant authorization, 39-table PostgreSQL backup/restore and cleanup. Chromium passed **14 of 15** tests. The role-assignment flow now found the target FacilityManager membership and reached role selection; it then timed out because the test used `#assignment-create-scope-type-0` and `#assignment-create-scope-hospital-0`, while the actual ScopeEditor prefixes those IDs with the membership ID. Application authorization was not reached or changed.
- PR #139 updates the browser test to use `#assignment-create-{membershipId}-scope-type-0` and `#assignment-create-{membershipId}-scope-hospital-0`, verifies Hospital scope and preserves the existing create/revoke assertions.

**Sixth replay — stale pre-PR #141 Web checkout — not a valid verification of the corrected scenario — 2026-11-30**

- Local run [#46379211016](https://github.com/HeapCare/HeapCare.Local/actions/runs/46379211016) started at 08:09:00 UTC and completed at 08:13:40 UTC. It passed the nine-service stack, real Keycloak identities/persisted role checks and the 39-table PostgreSQL logical backup/restore. Chromium passed **14 of 15** tests; the remaining failure was an assertion for the previous test scenario's text ("Temporary read-only facility support").
- Web PR #141 did not merge until 08:13:04 UTC, after the Local run had already checked out Web main. Therefore that run exercised the pre-#141 browser code and cannot validate the new fixture-target scenario. The Local branch did include the new `facilityViewerMembershipId` in its temporary synthetic browser manifest.
- Web PR #141 is now merged as `5a2a919691267c0dbd364755b93419558f528553`. The current Web test targets the actual seeded FacilityViewer membership, creates the department-scoped FacilityManager role, verifies the original Viewer assignment remains active and the legacy editor is locked, then revokes only the added Manager assignment.
- Web PR #140 is also merged as `5d1b0dbbb839e46af34cb56056de354f21bf6e40`; it defers membership/role/invitation/department requests until People & Access is opened.

**Seventh replay — Web #141 integrated; API create passed; list refresh/UI assertion failed — 2026-11-30**

- Local run [#46386145062](https://github.com/HeapCare/HeapCare.Local/actions/runs/46386145062) recorded these exact cross-repository checkouts: **Local** `0bce4bc72b6d7598c951df0548ab45fbc8651b6a`; **API** `6b234ddb0cda5e1d14fbb761076c15c7ea79b257`; **Web** `5a2a919691267c0dbd364755b93419558f528553`; **Observability** `84bc2ec84de9a1378ac376491d6f6e38dfdcabb6`. Local main was tested with the merged PR #60 head `e3f56b2530301b2469ae50ed15dccb59c58acdea`.
- It passed the full nine-service Compose stack, real Keycloak-issued tokens for all five persisted tenant roles, persisted multi-tenant authorization checks and the 39-table PostgreSQL logical backup/restore with matching row counts. Tooling validation also passed.
- Chromium passed **14 of 15** tests. The corrected test found the exact seeded FacilityViewer membership, added a Department-scoped FacilityManager assignment and received HTTP **201 Created**. The component's follow-up role-assignment list did not render a FacilityManager row with the expected reason. The failure is after create; it does not establish whether the GET returned a filtered/missing assignment or the client failed to render it.
- CI diagnostics ran and the isolated nine-service stack, Keycloak/PostgreSQL volumes, network and temporary secret were removed successfully.
- Web PR #142 is open and captures the post-create GET response; it asserts HTTP 200, both the new role code and exact Department scope/reason before checking the DOM. This distinguishes API visibility from UI rendering without changing product authorization.

**Eighth replay — Web PRs #137–#145 — Chromium still exposed the parent list unmount — 2026-11-30**

- Web PR #145 merged as `0a7e42d35f8594d14c55192118a09710f830283b` after full Web CI. It prevents an older in-flight assignment GET from overwriting a newer refresh and adds an out-of-order response regression test.
- Local run [#46388513271](https://github.com/HeapCare/HeapCare.Local/actions/runs/46388513271), first attempt, passed tooling validation, nine-service Compose, real-Keycloak persisted tenant/identity checks and the 39-table PostgreSQL logical backup/restore. Chromium passed **14 of 15** tests. The assignment POST returned 201 and the follow-up GET contained the exact new FacilityManager assignment with Active status, expected reason and Department scope, but the rendered row was still missing.
- Source review identified the product defect in the parent People & Access list: after a successful child role-assignment mutation, `refreshMemberships` set `loading=true`; the render condition replaced the entire membership-card tree with a loading paragraph. That unmounted `TenantRoleAssignmentManagement`, reset its expanded state and hid the fresh assignment. The request-generation guard in #145 could not fix a parent unmount.

**Ninth replay — Web PR #146 parent membership refresh fix — passed 2026-11-30**

- Web PR #146 merged as `00b99e40aeba080438e35f40d5dcc2bb4a124d2c` after exact-head Web CI passed unit tests, production build, Chromium browser E2E, real-OIDC suite discovery, Firefox/WebKit accessibility smoke, Docker/CSP smoke and cleanup.
- The parent now tracks the tenant/page that owns the loaded membership snapshot. While refreshing the same tenant/page, it retains the current membership cards and displays a separate `Refreshing memberships…` status. When the tenant/page changes, it hides the old snapshot until the matching query completes, avoiding cross-tenant stale display.
- A component regression test holds the parent membership refresh open after a child role-assignment mutation and proves the assignment manager remains expanded and the newly returned assignment remains visible until the parent refresh completes.
- Final Local run [#46388513271](https://www.github.com/HeapCare/HeapCare.Local/actions/runs/46388513271) passed **both jobs**: tooling validation and the complete nine-service Docker/API telemetry workflow. Exact checkout SHAs: Local merge ref `aee414548a77d0ac3d817cf91a923c4b3af0a8d7` (PR #60 head `68a71ce158c129c309efd59235e9817ed5a7fed4`); API `6b234ddb0cda5e1d14fbb761076c15c7ea79b257`; Web `00b99e40aeba080438e35f40d5dcc2bb4a124d2c`; Observability `84bc2ec84de9a1378ac376491d6f6e38dfdcabb6`.
- Nine-service Compose startup, real Keycloak-issued identities and persisted multi-tenant authorization passed. The verifier confirmed PlatformOperator-only identity lifecycle capabilities, the explicit PlatformOperator + FacilityViewer identity without privilege expansion, tenant-bound single-use invitation acceptance, independent role assignments and same-assignment Department write scope, patient/clinical denials and continued denial of every IPD route for all current roles.
- PostgreSQL logical backup and isolated restore passed for **39 application tables with matching row counts**.
- Chromium real-Keycloak Authorization Code + PKCE: **15 passed**. The keyboard-driven HospitalAdmin role-assignment journey found the seeded FacilityViewer membership, created a Department-scoped FacilityManager assignment, received and asserted the authoritative GET, rendered the assignment while the parent membership list refreshed, revoked only the new Manager assignment, and kept the original Viewer assignment active. The same suite passed PatientRegistrar settled-receipt printing, PlatformOperator provisioning-tenant create/close, HospitalAdmin invitation create/resend/revoke, role workflows and the other authenticated journeys.
- Firefox authenticated six-role baseline: **6 passed, 1 intentionally skipped** (the mutating custom-role lifecycle scenario is Chromium-only). WebKit authenticated six-role baseline: **6 passed, 1 intentionally skipped**.
- Failure diagnostics were not needed. The isolated nine-service stack, Docker containers, network, volumes and CI-only secret were removed successfully. No production credentials or real patient data were used.

The automated Local workflow is accepted for this exact repository SHA set. Manual Windows/macOS/Ubuntu, Edge/Safari, NVDA/JAWS/VoiceOver, contrast, zoom/reflow and qualified WCAG 2.2 AA review remain open under HeapCare.Doc #201.

**Acceptance boundary:** This proves synthetic integrated flows against the current local stack. It does not certify native assistive technology, full WCAG 2.2 AA, hospital pilot readiness, production disaster recovery or clinical safety. Manual Windows/macOS/Ubuntu, Edge/Safari, NVDA/JAWS/VoiceOver and contrast/zoom/reflow review remain open under Doc #201.
