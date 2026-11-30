# Patient Chart visit-history timeline — Local integrated acceptance replay

## Purpose

Verify the first read-only OPD visit-history timeline as part of the real local hospital stack after API #183 and Web #151 were merged. This run is an integration regression check on synthetic data; it is not a clinical policy approval, production readiness assessment, privacy/legal opinion or WCAG certification.

## Exact repository revisions expected at workflow checkout

- HeapCare.Local: this pull-request merge ref.
- HeapCare.Api main: `b436f48ebaf69efd5abc4f167f8588916e956bb7` (API PR #183 — scoped patient clinical history).
- HeapCare.Web main: `ae06028b71944f18f1ffd4e89ed75fd7248c940f` (Web PR #151 — clinical visit-history panel).
- HeapCare.Observability main: `84bc2ec84de9a1378ac376491d6f6e38dfdcabb6`.

The Local CI workflow checks out the current API, Web and Observability `main` branches. The job log must print and verify the actual SHAs. If any expected SHA differs, report the revision actually tested; do not infer coverage from this document.

## Required integrated checks

1. The complete nine-service Docker Compose stack becomes healthy and Local validation checks succeed.
2. API configuration, Keycloak OIDC issuer/audience, tenant context, PostgreSQL and telemetry collector start with ephemeral CI-only secrets.
3. Existing persisted tenant membership and hospital/department assignment rules remain enforced.
4. API unit and PostgreSQL integration suites include the clinical history coverage from API #183:
   - authorized hospital-scoped ClinicalUser sees visit summaries;
   - a split assignment cannot compose `patient.identity.read` and `encounter.read`;
   - a department-scoped clinician cannot see sibling-department history;
   - the response does not contain patient demographics/identifier or signed note/amendment text;
   - the read is recorded by metadata-only audit middleware.
5. Web built from PR #151 includes the identity-confirmation gate and summary-only timeline:
   - no patient-history request occurs before identity confirmation;
   - after confirmation, the UI requests the known patient and encounter department;
   - the timeline displays visit metadata and supports bounded paging;
   - stale responses are discarded when the patient/encounter context changes.
6. Existing real-Keycloak Authorization Code + PKCE browser journey and authenticated six-role Firefox/WebKit accessibility baselines pass.
7. PostgreSQL logical backup and isolated restore succeeds with matching application-table row counts.
8. API-to-Collector-to-Jaeger traces, PostgreSQL/Npgsql database span and ASP.NET Core request metrics remain observable.
9. Docker containers, network, volumes and CI-only secrets are cleaned up on completion.

## Explicit scope boundaries

- Synthetic CI patient data only; never connect to production patient records for this acceptance run.
- No patient name/MRN search, DOB, demographics, note text, amendment text, diagnosis, prescription, invoice, payment or billing ledger in the timeline.
- The UI does not grant access; the API requires `patient.identity.read` and `encounter.read` from the same active role assignment and enforces hospital/department scope.
- No new permission, role grant, receptionist/cashier visibility, cross-hospital lookup, TenantAdmin clinical access or IPD access.
- This does not approve professional credentialing or doctor-specific clinical privileges; see HeapCare.Doc #245.
- Patient identity and billing ledger policy stays gated by HeapCare.Doc #254.
- Manual accessibility acceptance and production readiness remain open under HeapCare.Doc #201 and #197 respectively.

## Evidence record

Pending this PR's two required Local jobs. Record before merge:
- Workflow run URL and both job conclusions.
- Exact Local/API/Web/Observability SHAs logged by the workflow.
- Real-Keycloak Chromium pass count and Firefox/WebKit baseline counts.
- API test totals and any patient-history-specific regression result in job logs.
- PostgreSQL application table count and matching source/restore row counts.
- Trace/metric smoke result and cleanup result.

Do not mark acceptance passed until both required jobs succeed on the exact revisions recorded by the workflow.

## Completed evidence — 2026-11-30

<details>
<summary>Full-stack acceptance record</summary>

Workflow: [Local PR #63 full-stack verification run #46413418801](https://github.com/HeapCare/HeapCare.Local/actions/runs/46413418801)

Both PR jobs succeeded:
- `validate` — passed.
- `Full nine-service Docker stack and API telemetry verification` — passed.

Exact cross-repository revisions recorded by the workflow:
- Local PR head: `669cbecde10d7d4065f93e0b357dd7847d43cbb3`.
- API: `b436f48ebaf69efd5abc4f167f8588916e956bb7`.
- Web: `ae06028b71944f18f1ffd4e89ed75fd7248c940f`.
- Observability: `84bc2ec84de9a1378ac376491d6f6e38dfdcabb6`.

Observed results:
- The complete nine-service Compose stack started and passed its smoke checks.
- Real Keycloak issuer/discovery and issued-token issuer/audience validation passed.
- Persisted real-Keycloak identities for the five tenant roles and the separate PlatformOperator were verified; same-assignment permission/scope enforcement, invitation lifecycle, role assignment, tenant separation and ClinicalUser OPD note signing/amendment boundaries passed.
- Real-Keycloak Authorization Code + PKCE Chromium browser acceptance: **15 passed**. This included persisted tenant workspace, FacilityManager/PatientRegistrar/ClinicalUser access, settled receipt printing, PlatformOperator keyboard control-plane flow, scoped role assignment and invitation lifecycle.
- Authenticated six-role Firefox baseline: **6 passed**.
- Authenticated six-role WebKit baseline: **6 passed**.
- PostgreSQL logical backup and isolated restore: **39 application tables** restored with matching row counts.
- API-to-Collector-to-Jaeger traces, an Npgsql database span and Collector-fed API request metrics verified.
- Full-stack cleanup stopped and removed all nine containers, CI volumes and network; CI-only secret material was cleaned.

This verifies the merged API and Web implementation in the Local synthetic environment. It does not certify clinical policy, privacy/legal compliance, manual WCAG conformance, production disaster recovery or production readiness.

</details>
