# OPD e-prescription lifecycle — real-Keycloak acceptance

**Date:** 1 December 2026  
**Status:** In progress — corrected API head passed CI, PostgreSQL and Docker; rerunning full real-Keycloak acceptance  
**Local branch:** `test/opd-prescription-real-oidc-acceptance-20261201`  
**API ref:** `feat/opd-eprescription-lifecycle-main`  
**Validated API head:** `6464359b9156ca497dd7d1f6e1a853f945a7f896`

## Purpose

Extend the isolated nine-service Local stack to verify the OPD e-prescription lifecycle using real Keycloak-issued synthetic identities and ephemeral PostgreSQL records. This acceptance covers the implemented draft/sign/cancel lifecycle and the pending pharmacy hand-off outbox only.

## Identities and authorization model

- **Verified doctor:** synthetic ClinicalUser with reviewed staff identity link, active hospital/department assignment, verified in-date credential, OPD encounter signing/amendment privileges, and separate `opd.prescription.sign` and `opd.prescription.cancel` clinical capabilities. Receives a hospital-scoped custom API role for prescription read/manage/sign/cancel and catalogue read.
- **Unverified doctor:** second synthetic ClinicalUser with the same prescription API role but no staff identity link, verified credential or prescription clinical capabilities. Draft creation may be permitted; sign/cancel must fail closed.
- **Catalogue manager:** a FacilityViewer with a separate hospital-scoped custom role granting only catalogue read/manage. It must not gain prescription authoring or signing permissions.
- **Role governance:** the existing five system roles must remain unchanged. Only a tenant-wide HospitalAdmin may create and assign these six explicitly governed prescription/catalogue custom-role permissions. Restricted membership delegators must remain denied.

## Required checks

1. Hospital-scoped catalogue manager creates and lists two synthetic catalogue entries; a prescriber can read but cannot create catalogue entries.
2. Verified doctor creates an unsigned prescription draft linked to its own signed OPD encounter, with patient/department/prescriber attribution and medication snapshot preserved.
3. Original prescriber updates the draft; previous items become voided and only the replacement item remains active.
4. Unverified ClinicalUser with equivalent API grants can create an unsigned draft but cannot sign it without independent clinician verification/capability. A different prescriber cannot sign someone else's draft.
5. Verified prescriber signs the draft; signed attribution and one Pending `PrescriptionSigned` pharmacy hand-off are returned.
6. Unverified doctor cannot cancel a signed prescription. The verified original prescriber can cancel with an attributed reason, generating a second Pending `PrescriptionCancelled` hand-off.
7. The cancelled prescription can be reissued only through a new draft referencing the cancelled original for the same patient and encounter.
8. PostgreSQL confirms two unique idempotency keys, one signed event, one cancelled event, two Pending events, zero acknowledged events, one active item and one voided item on the original prescription.
9. The test explicitly proves no pharmacy acknowledgement, dispensing, stock deduction or nursing MAR path exists in this increment.

## Safety boundaries

All identities, patients, encounters, medication catalogue entries and prescription records are synthetic and confined to the ephemeral CI environment. The medication data is test-only and is not a clinical recommendation. A pending hand-off event is not pharmacy receipt or dispensing. This acceptance does not authorize production prescribing policy, formulary governance or production role activation.


## Initial real-Keycloak run and corrective fix

The first Local run [#46613281659](https://github.com/HeapCare/HeapCare.Local/actions/runs/46613281659) used API head `873a90e48c25996312c5d1bf2c0cbfb78f295fbe`. It passed stack setup, Keycloak role/identity checks and reached prescription draft update. The update returned HTTP 500 because the unique database index `(TenantId, PrescriptionId, SortOrder)` includes voided historical item rows, while the implementation reused a previous sort order.

The correction is API commit `846c7f4b1c5697b9486ed6b384a63c181a0f0d70`: new draft revision rows are assigned sort-order values after the highest historical row, preserving old voided rows without colliding with the unique index. API regression coverage is included in commit `6464359b9156ca497dd7d1f6e1a853f945a7f896`.

## Corrected-head API checks

- API CI passed on `6464359b9156ca497dd7d1f6e1a853f945a7f896`: [#46613901390](https://github.com/HeapCare/HeapCare.Api/actions/runs/46613901390).
- PostgreSQL migration rehearsal passed on the same head: [#46613901344](https://github.com/HeapCare/HeapCare.Api/actions/runs/46613901344).
- Docker integration passed on the same head: [#46613901782](https://github.com/HeapCare/HeapCare.Api/actions/runs/46613901782).

A new Local run from this commit must prove the end-to-end prescription update, signing, cancellation and reissue flow against the corrected API SHA before this acceptance can be marked PASS.
