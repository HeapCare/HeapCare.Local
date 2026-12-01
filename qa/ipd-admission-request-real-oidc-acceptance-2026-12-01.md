# IPD admission-request and approval — real-Keycloak acceptance

**Date:** 1 December 2026  
**Status:** Passed — exact-ref real-Keycloak and nine-service acceptance  
**Local PR:** HeapCare.Local #67  
**Local branch:** `test/clinician-oidc-acceptance-rebased-20261201`  
**API ref:** `feat/ipd-admission-request-lifecycle`  
**Validated API commit:** `167b813515063a79799b606b992610aa0e6ad830`

## Scope

Extend the existing isolated nine-service Docker, Keycloak, PostgreSQL and real-OIDC acceptance harness to verify the OPD-to-IPD request workflow using synthetic identities and records only.

The acceptance uses two separately authenticated Keycloak users:

- **Requesting clinician:** a synthetic ClinicalUser with an approved staff identity link, verified in-date credential, active OPD signing/amendment privileges and the independent `ipd.admission.request` clinical capability. Its custom membership role assignment grants `inpatient.admission.request` only within one department.
- **Admission coordinator:** a separate synthetic Keycloak identity with a custom role assignment granting `inpatient.admission.approve` only at the hospital scope.

## Required checks

1. The verified clinician submits a pending admission request only against its own signed/closed OPD encounter, with hospital, patient, source department and requester OIDC attribution preserved.
2. A duplicate pending request for the same encounter is rejected.
3. The requester can read its own request; the hospital-scoped coordinator can list and read pending requests.
4. The requester cannot approve its own request. The coordinator cannot submit requests or bypass approval through direct admission creation. The requester cannot directly create or read inpatient episodes.
5. A different coordinator approves the request with an attributed reason. Replaying approval returns the same linked admission identifier.
6. PostgreSQL confirms exactly one inpatient episode linked to the request, exactly one request-submitted audit, exactly one request-approved audit and exactly one admission-created audit.
7. PostgreSQL confirms no bed placement is created by request approval.
8. The original five system roles receive no new IPD permission grants. The actual requester requires both a custom role permission and the independently verified clinical capability.

## Validation history and final result

Two initial Local runs exposed separate authorization gaps: the first showed that custom IPD roles could not be created, and the second showed that the resulting custom role could not be assigned to the verified requester. Both gates were corrected with a narrow exception for tenant-wide HospitalAdmin assignments carrying `membership.manage`; ordinary grants still require same-assignment delegation and target scopes remain inside effective membership-management scope. Regression tests prove HospitalAdmin create/assign succeeds while a restricted membership delegator is denied. A missing parenthesis found by the first build of the assignment fix was corrected before the passing run.

The final Local acceptance run [#46607789495](https://github.com/HeapCare/HeapCare.Local/actions/runs/46607789495) checked out exactly API commit `167b813515063a79799b606b992610aa0e6ad830` and completed successfully. The full-stack acceptance reported the IPD requester/coordinator workflow, attributed domain audits, exactly one admission, idempotent approval and zero automatic bed placements.

## Safety boundary

All identities, patient records, OPD encounters and IPD requests are synthetic and live only in the ephemeral CI Keycloak/PostgreSQL stack. This acceptance does not authorize production role activation, clinical policy approval, pharmacy/medication administration, bed reservation or deployment.


## Final verification results

- Local tooling/Compose/observability validation: **passed**.
- Full nine-service Docker stack and API telemetry verification: **passed**.
- Real-Keycloak OIDC IPD workflow: **passed**. Verified clinician submits from its own signed OPD encounter; a separate hospital-scoped coordinator approves. Self-approval, coordinator-request, direct-admission bypass and requester-direct-admission access denials are confirmed.
- Duplicate pending request: **HTTP 409**.
- Approval replay: returns the same linked admission ID.
- PostgreSQL assertions: exactly one linked admission; exactly one request-submitted, request-approved and admission-created audit event with correct OIDC actors; **zero bed placements**.
- PostgreSQL logical backup/restore: **44 application tables** restored with matching row counts. This is a CI smoke test, not a production PITR/DR drill.
- Chromium real Keycloak Authorization Code + PKCE browser suite: **15 passed**.
- Firefox authenticated accessibility baseline: **6 passed, 1 intentionally skipped**.
- WebKit authenticated accessibility baseline: **6 passed, 1 intentionally skipped**.
- Isolated stack, CI-only secrets and volumes: cleaned up.
- Passing run: [Local workflow #46607789495](https://github.com/HeapCare/HeapCare.Local/actions/runs/46607789495). Local source head: `2870e030eaad0d78739f37cadebf7bdb100a525f`. API source head: `167b813515063a79799b606b992610aa0e6ad830`.

## Delegation guard correction

The request and approval permissions remain absent from the baseline system roles. Their custom roles may be created and assigned only by an active tenant-wide `HospitalAdmin` assignment that holds `membership.manage`. The target assignment scope is still limited by the administrator's effective `membership.manage` scopes. Ordinary permissions mixed into a custom role must also be held by that same HospitalAdmin assignment. Restricted custom membership delegators remain unable to create or assign the two IPD permissions. The service's independent verified-clinician `ipd.admission.request` capability check remains mandatory for request submission.


## Final validation result — PASS

The corrected exact API head `167b813515063a79799b606b992610aa0e6ad830` passed all required checks:

- API CI: [#46607717262](https://github.com/HeapCare/HeapCare.Api/actions/runs/46607717262) — passed.
- PostgreSQL migration rehearsal: [#46607717253](https://github.com/HeapCare/HeapCare.Api/actions/runs/46607717253) — passed.
- Docker integration verification: [#46607717234](https://github.com/HeapCare/HeapCare.Api/actions/runs/46607717234) — passed.
- Local full nine-service real-Keycloak acceptance: [#46608817983](https://github.com/HeapCare/HeapCare.Local/actions/runs/46608817983) — passed.
- Companion Local tooling/Compose/telemetry validation: [#46608809539](https://github.com/HeapCare/HeapCare.Local/actions/runs/46608809539) — passed.

The successful full-stack log records the IPD acceptance as passed: a department-scoped verified clinician submitted the request, a separate hospital-scoped coordinator approved it, self-approval and permission-boundary bypasses were denied, approval replay returned the same episode, the audit trail showed the expected actors, PostgreSQL contained exactly one linked admission and zero bed placements.

The same run completed 15 Chromium real-OIDC browser tests (15 passed), and Firefox/WebKit authenticated accessibility baselines (6 passed and 1 expected skip per browser). It also confirmed the clinician signing positive and negative paths, invitation/role-assignment authorization, logical PostgreSQL backup/restore smoke (44 tables restored with matching row counts), and end-to-end telemetry. This is not a production DR/PITR drill or manual WCAG sign-off.

## Merge sequencing

- API PR #189 remains the shared clinician authorization foundation and must merge first.
- API PR #190 is green and ready for review but remains stacked on #189. Retarget/rebase it onto `main` only after #189 merges, then rerun all exact-head checks.
- Local PR #67 contains the feature-specific real-OIDC acceptance and must remain unmerged until the matching API implementation reaches `main`; it currently pins the API feature branch for pre-merge validation.


## Latest Local PR-head verification

The Local tooling and full-stack workflow was rerun after the acceptance branch's final documentation update. The latest PR-head run is [#46612215103](https://github.com/HeapCare/HeapCare.Local/actions/runs/46612215103), with Local source head `7884587ad52ff7e9ed12e8845cd095a53cafc138` and exact API checkout `167b813515063a79799b606b992610aa0e6ad830`.

This latest run again passed:
- Tooling, Compose, Keycloak realm and observability validation.
- Full nine-service Docker stack and API telemetry verification.
- Real-Keycloak IPD request and independent hospital approval: the log confirms the department-scoped verified clinician request, separate hospital-scoped coordinator approval, self-approval and permission-boundary denials, replay-safe single episode creation, attributed domain audits, and no automatic bed placement.
- Chromium real OIDC browser acceptance: 15 passed.
- Firefox accessibility baseline: 6 passed, 1 expected skip.
- WebKit accessibility baseline: 6 passed, 1 expected skip.
- PostgreSQL logical backup/restore smoke test and isolated cleanup.

This is the newest Local PR-head run and supersedes the earlier #46608817983 evidence above.
