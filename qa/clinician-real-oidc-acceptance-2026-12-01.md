# Clinician authorization and OPD signing — real-Keycloak acceptance

**Date:** 2026-12-01  
**Status:** Exact-ref integrated acceptance passed against merged API/Web main  
**Local branch:** `test/clinician-main-acceptance`  
**API checkout:** merged `HeapCare.Api/main`, commit `3da60777f231c4cafabf6487399e480ff7d09fe4`  
**Web checkout:** merged `HeapCare.Web/main`, commit `f528136dee6108add00176d0cc2975c43aa1d2fb`  
**Observability checkout:** `HeapCare.Observability/main`, commit `84bc2ec84de9a1378ac376491d6f6e38dfdcabb6`  
**Local checkout / run:** [Local workflow #46578793915](https://github.com/HeapCare/HeapCare.Local/actions/runs/46578793915), Local commit `12f21837297b5da2503aae49f1eaf1cb4dbbbe56`.

## Result summary

Run [#46578793915](https://github.com/HeapCare/HeapCare.Local/actions/runs/46578793915) completed successfully with both Local workflow jobs green.

Both workflow jobs passed:
- Local tooling / Compose / telemetry validation.
- Full nine-service Docker stack and API telemetry verification.

The full run built and started the nine-service stack, verified Keycloak and persisted authorization flows, restored the PostgreSQL logical backup, executed 15 Chromium real-OIDC browser tests (15 passed), executed Firefox and WebKit authenticated accessibility baselines (each 6 passed and 1 intentionally skipped), and cleaned up the isolated stack and CI-only volumes/secrets.

## Clinician authorization checks

The full-stack log confirms the real Keycloak acceptance script completed the independent verified-clinician positive path and the separate unverified ClinicalUser 403 path.

The ephemeral CI environment creates two separate real Keycloak ClinicalUser identities. Synthetic records are seeded only into the isolated CI database.

### Verified clinician identity

One synthetic test clinician has:
- A real Keycloak OIDC identity and active tenant membership.
- Exactly one approved active staff identity link.
- An active hospital and department staff assignment.
- Independently attributed verified, in-date professional credential evidence.
- Active approved `opd.encounter.sign` and `opd.encounter.amend` capabilities.

This identity successfully:
1. Creates and saves the OPD draft.
2. Signs the encounter.
3. Closes the signed encounter.
4. Adds an append-only amendment.
5. Receives correct signer/author attribution.

### Unverified ClinicalUser identity

A second real Keycloak ClinicalUser has only the permitted generic role membership. It has no staff identity link, verified credential or clinical privilege.

This identity successfully creates and saves an unsigned OPD draft, but:
- Encounter signing returns HTTP 403.
- Amendment returns HTTP 403.
- Re-reading the encounter confirms it remains `InProgress`, with no signed timestamp, signer subject or amendment.
- A PatientRegistrar cannot read the clinical encounter.

This proves that generic ClinicalUser membership is not enough to create a signed clinical record. The API enforces the effective clinician gate independently of the Web interface.

## Real OIDC metadata-route denial matrix

The script reports seven real Keycloak identity/role contexts. Each was checked against 12 protected clinician-management endpoints, giving 84 expected HTTP 403 denials.

The same run tested seven Keycloak identity/role contexts against the 12 clinician identity, credential and privilege-management endpoints. The expected 403 denials passed for all 84 attempts. No default tenant role or PlatformOperator context gained permission to manage clinician metadata.

## Database and browser checks

- PostgreSQL logical backup and isolated restore smoke passed; the restored database contained 42 application tables with matching row counts.
- Chromium real Keycloak Authorization Code + PKCE browser suite: **15 passed**.
- Firefox authenticated accessibility/browser baseline: passed.
- WebKit authenticated accessibility/browser baseline: passed.
- API telemetry path from ASP.NET Core through OTLP Collector to Jaeger was verified, including an Npgsql database span and Collector-fed ASP.NET Core request metrics.
- Isolated Docker stack and CI-only credentials/volumes were cleaned up.

The logical backup/restore result is a CI smoke test. It is not a production-provider PITR or disaster-recovery drill. Browser smoke checks do not constitute manual WCAG 2.2 AA conformance sign-off.

## Safety boundaries

- No production role grants were added by the Local test.
- No real patient or clinician information was used; all test records are synthetic.
- No prescription, pharmacy dispensing, medication inventory or nursing MAR workflow is claimed as implemented by this acceptance run.
- Clinical privilege approval remains a hospital-governance responsibility; the CI fixture only creates synthetic pre-reviewed states to test the API.
- API PR #184 has been merged; this run validates its code from API `main`.

## Next acceptance increments

1. Preserve this real-Keycloak positive and negative sign/amend coverage in Local CI.
2. Extend acceptance to signed prescription creation/cancellation and idempotent pharmacy hand-off when API #186 is implemented.
3. Retain manual OS/screen-reader accessibility review separately from automated browser checks.
