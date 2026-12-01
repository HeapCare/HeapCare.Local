# OPD e-prescription lifecycle — real-Keycloak acceptance

**Date:** 1 December 2026  
**Status:** In progress — exact-ref full-stack acceptance has been added  
**Local branch:** `test/eprescription-oidc-acceptance-20261201`  
**API ref:** `feat/opd-eprescription-lifecycle-main`  
**Expected API commit:** `873a90e48c25996312c5d1bf2c0cbfb78f295fbe`

## Scope

Extend the isolated nine-service Docker, Keycloak and PostgreSQL acceptance harness to verify the OPD prescription lifecycle using synthetic users, patients, OPD encounters and catalogue data only.

The acceptance separates three actors and authorization layers:

- **Hospital administrator:** creates two governed custom roles and assigns them explicitly. The six prescription/catalogue permissions remain absent from all five baseline system roles.
- **Verified clinician:** a real Keycloak ClinicalUser with approved staff identity link, active hospital/department assignment, independently verified in-date credential and `opd.prescription.sign` / `opd.prescription.cancel` clinical capabilities. A department-scoped custom role provides the prescription API permissions.
- **Pharmacy user:** a separate real Keycloak identity with a hospital-scoped custom role that can manage the hospital-owned medication catalogue. It does not receive clinical prescription signing/cancellation capabilities.

The workflow pins the full-stack API checkout to the e-prescription feature branch and checks the exact committed migration before starting the full stack.

## Required acceptance checks

1. The HospitalAdmin can create a Clinical prescription custom role and a separate Pharmacy catalogue custom role without granting any of those permissions to baseline system roles.
2. The HospitalAdmin assigns the Clinical role only at the selected department scope and the Pharmacy catalogue role only at the hospital scope.
3. Pharmacy can create a synthetic medication catalogue item; the clinician can read it, but cannot create or deactivate catalogue items.
4. The verified clinician creates a prescription draft against its own signed OPD encounter. The patient, encounter, prescriber issuer/subject and staff profile identity remain linked.
5. The verified clinician updates the unsigned draft and signs it using the independent clinician privilege. The prescription becomes immutable and emits one pending `PrescriptionSigned` hand-off outbox event.
6. The verified clinician cancels the signed prescription with a required reason and attributed issuer/subject. One pending `PrescriptionCancelled` hand-off outbox event is emitted.
7. A replacement draft can reference only the cancelled predecessor from the same patient and encounter.
8. A separate unverified ClinicalUser with the same prescription API role may create a draft but receives HTTP 403 when attempting to sign. The draft remains unsigned with no signer attribution or pharmacy hand-off.
9. PostgreSQL confirms the original prescription is Cancelled, correctly attributed, has exactly one pending signed and one pending cancelled hand-off, and exactly one replacement linked to the original.

## Validation status

API branch PR #188 has the committed migration `20261201060052_AddOpdPrescriptions`. The exact API head `873a90e48c25996312c5d1bf2c0cbfb78f295fbe` has passed:
- CI [#46609688745](https://github.com/HeapCare/HeapCare.Api/actions/runs/46609688745)
- PostgreSQL Migration Rehearsal [#46609688968](https://github.com/HeapCare/HeapCare.Api/actions/runs/46609688968)
- Docker Integration Verification [#46609689014](https://github.com/HeapCare/HeapCare.Api/actions/runs/46609689014)

The Local real-Keycloak acceptance workflow has been updated to pin that API branch and verify the migration files. The full-stack Local run is expected to build Keycloak/PostgreSQL/API/Web/observability, execute the real-OIDC acceptance script and browser suite, then clean up ephemeral volumes and credentials. It has not yet passed; do not treat API CI as a substitute for the Local end-to-end acceptance.

## Scope and safety boundary

All identities, patient records, medication catalogue entries, encounters and prescriptions are synthetic and live only in the ephemeral CI Keycloak/PostgreSQL stack. The pharmacy hand-off records are pending outbox events only. This acceptance does **not** claim pharmacy acknowledgement, dispensing, stock deduction, controlled-drug register, medication administration record (MAR), refill, billing or national e-prescription interoperability. No production role grants are added.