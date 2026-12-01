# OPD e-prescription — real-Keycloak acceptance

**Date:** 1 December 2026  
**Status:** In progress — full-stack acceptance not yet run  
**Local branch:** `test/eprescription-real-oidc-acceptance-20261201`  
**API ref:** `feat/opd-eprescription-lifecycle-main`  
**API commit pinned by PR #188:** `6464359b9156ca497dd7d1f6e1a853f945a7f896`

## Scope

Exercise the existing OPD e-prescription API through the real isolated Keycloak/PostgreSQL nine-service Local stack. All catalogue entries, OPD patients, encounters and prescription line values are synthetic placeholders and are not clinical advice.

## Required acceptance

1. A separately assigned Hospital A catalogue manager creates and searches a synthetic medication catalogue entry; duplicate code is rejected.
2. A verified clinician with a department-scoped API role and independent `opd.prescription.sign` / `opd.prescription.cancel` privileges creates and updates a draft for its own signed OPD encounter.
3. Only the original issuer/subject signs the draft; signing stores OIDC attribution and a pending `PrescriptionSigned` pharmacy hand-off.
4. A signed prescription is immutable. Cancellation requires an attributed reason and creates a pending `PrescriptionCancelled` hand-off.
5. A replacement draft must explicitly reference a cancelled prescription for the same patient and encounter; the replacement may be signed independently.
6. An unverified ClinicalUser receives only an unsigned draft. Even when granted the API sign permission, sign returns 403 and the draft remains unsigned with no hand-off.
7. PatientRegistrar without prescription-read permission cannot read the prescription.
8. PostgreSQL confirms the signed/cancelled/replacement hand-off rows remain Pending and unacknowledged; the unverified draft emits no hand-off.

## Safety boundary

This verifies the API's controlled draft/sign/cancel/outbox foundation only. It does not test or claim pharmacy acknowledgement, dispensing, stock deduction, controlled-drug processing, medication administration (MAR), refill or billing integration, national formulary integration, clinical appropriateness, or production readiness.
