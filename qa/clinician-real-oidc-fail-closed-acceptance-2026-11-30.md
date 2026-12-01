# Clinician API real-Keycloak fail-closed acceptance — expanded coverage 2026-12-01

## Latest expanded run — 2026-12-01

**PARTIAL PASS — clinician fail-closed authorization passed; the full-stack browser job failed later in the PatientRegistrar appointment-cancellation UI check.**

- Local PR: [#64](https://github.com/HeapCare/HeapCare.Local/pull/64)
- Workflow: [Local tooling validation — pull request run 46463060721](https://github.com/HeapCare/HeapCare.Local/actions/runs/46463060721)
- Full-stack job ID: `142004215595`
- Tooling-validation job ID: `142004214663`
- Local branch commit: `a9b79eb03175615889e0dea4a89ae5597c76441d`
- API checkout commit: `5126901c8d83a0a6d72239ab41ecf390522b531f` (HeapCare.Api PR #184 branch)
- API PR: [HeapCare.Api#184](https://github.com/HeapCare/HeapCare.Api/pull/184), still draft
- Web checkout: `7ba9d79a728ea72bddd11711400c6283fcd75dd6`

**Historical coverage boundary:** run `46463060721` checked out API commit `5126901c8d83a0a6d72239ab41ecf390522b531f`. Its log explicitly reports 11 clinician routes. It is valid evidence for that earlier API revision only; it does not validate the subsequent credential-revocation route or the latest API feature-branch head.

Both Local workflow jobs completed successfully. The full-stack job built and ran the complete nine-service Compose stack, completed the real-Keycloak acceptance, passed the database backup/restore smoke test, passed Chromium Authorization Code + PKCE, passed the Firefox/WebKit authenticated accessibility baseline, and removed the isolated stack and CI-only secrets/volumes.

## Real OIDC clinician authorization checks

The acceptance script used the existing ephemeral Keycloak realm and temporary CI client. It obtained signed access tokens from the real local Keycloak issuer and sent them to the API with the persisted Tenant A membership context. It did not use the test JWT issuer or inject permissions into the API.

One synthetic staff profile was created in the isolated Tenant A / Hospital A / Department A fixture. The 30 November baseline used 11 clinician identity, credential and privilege endpoints for each of the six identity/role contexts. The expanded 1 December run #46553363162 executed the current 12-route API surface for those same six real OIDC identities, including identity-link revocation and credential-evidence revocation.

1. HospitalAdmin
2. FacilityManager
3. FacilityViewer
4. PatientRegistrar
5. ClinicalUser
6. PlatformOperator with an explicit FacilityViewer membership in Tenant A

**Historical result:** all 66 requests (11 routes × 6 identities) returned HTTP 403 as expected on the earlier API revision.

**Expanded 1 December result:** the current run's log confirms that all six real OIDC identity/role contexts receive HTTP 403 on all 12 clinician routes — **72/72 expected denials**. No current role or PlatformOperator status gained clinician authority.

The API permission-catalogue assertion also verified that none of the seven clinician permission codes are exposed as assignable tenant permissions:

- `clinician.identity.read`
- `clinician.identity.link.request`
- `clinician.identity.link.approve`
- `clinician.credential.read`
- `clinician.credential.manage`
- `clinician.privilege.read`
- `clinician.privilege.manage`

The historical run emitted the explicit result:

> Verified real Keycloak-issued tokens for HospitalAdmin, FacilityManager, FacilityViewer, PatientRegistrar, ClinicalUser and PlatformOperator+FacilityViewer receive HTTP 403 on all 11 clinician identity, credential and privilege routes; the synthetic staff profile remains outside clinical authority until permission approval.

The historical run proves real OIDC authentication plus fail-closed authorization for its 11-route API revision. The 1 December run proves the same for the current 12-route API feature branch. Neither result proves positive clinician workflow authorization or clinical approval.

## Historical database and browser checks (30 November)

- PostgreSQL logical backup and isolated restore succeeded. **42 application tables** were restored with matching row counts.
- Chromium real Keycloak Authorization Code + PKCE sign-in and persisted workspace acceptance passed.
- Firefox and WebKit authenticated accessibility baselines passed for HospitalAdmin, FacilityManager, FacilityViewer, PatientRegistrar, ClinicalUser and PlatformOperator.
- Existing invitation, role-assignment, OPD note immutability, platform lifecycle and multi-tenant isolation acceptance steps also passed in this run.
- Docker cleanup completed successfully; the workflow removed the isolated stack and test-only secrets/volumes.

The backup/restore check is a logical dump/restore smoke test, not a production provider PITR or disaster-recovery drill.

## Safety and merge dependency

- No production role grants or clinical permissions were added.
- No prescription, diagnosis, pharmacy hand-off or clinical-signing path was enabled.
- The Local workflow currently pins the API checkout to `feat/clinician-identity-credential-foundation` so this draft PR validates the implementation in API PR #184.
- **Do not merge Local PR #64 before API PR #184 is approved and merged.** After the API PR is merged, change the Local workflow API checkout back to `main` and re-run this full-stack suite before considering Local PR #64 for merge.

## Non-blocking CI warnings

The successful run emitted existing package warnings for prerelease OpenTelemetry dependencies (`NU5104`) and GitHub Actions warnings that some actions target deprecated Node.js 20 and are being forced onto Node.js 24. Neither warning failed the acceptance run; both should be tracked separately as build/CI hygiene work.
