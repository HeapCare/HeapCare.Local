# IPD admission-request and approval — real-Keycloak acceptance

**Date:** 1 December 2026  
**Status:** In progress — latest API role-delegation fix is being validated  
**Local PR:** HeapCare.Local #67  
**Local branch:** `test/clinician-oidc-acceptance-rebased-20261201`  
**API ref:** `feat/ipd-admission-request-lifecycle`  
**Expected API commit for the rerun:** `b579743e479543bb9ce52ab38736c0059ce00337`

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

## Initial validation observation

The first Local full-stack run correctly reached the real-Keycloak acceptance script but attempted to create the IPD requester custom role against API commit `09630f07fcc55c0ba26e6754683360494feaf2d5`. That revision's generic delegation rule returned HTTP 403 because it required an administrator to already hold the IPD permission it was assigning.

A narrow API correction was then committed as `b579743e479543bb9ce52ab38736c0059ce00337`: only a tenant-wide HospitalAdmin may delegate the two explicitly assignable IPD request/approval permissions through custom roles. Other permissions retain same-assignment delegation checks, and baseline system roles are unchanged. The Local workflow must be rerun against this newer API head before the acceptance can be marked passed.

## Safety boundary

All identities, patient records, OPD encounters and IPD requests are synthetic and live only in the ephemeral CI Keycloak/PostgreSQL stack. This acceptance does not authorize production role activation, clinical policy approval, pharmacy/medication administration, bed reservation or deployment.
