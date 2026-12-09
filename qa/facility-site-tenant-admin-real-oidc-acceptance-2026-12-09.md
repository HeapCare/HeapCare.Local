# FacilitySite Tenant Administration — Real-Keycloak Acceptance

**Status:** Pending exact-head Local full-stack CI. This document records the acceptance scope for API PR #219 and does not claim successful execution.

## Exact cross-repository refs

- HeapCare.Api: `771a3c4948e09f3d2698bdf4d17588a8cc8b9fc4` — [PR #219](https://github.com/HeapCare/HeapCare.Api/pull/219)
- HeapCare.Web: `f93bfb10169a0b1f3544bf63db1901338dc6f5ce` (mainline)
- HeapCare.Local: `test/facility-site-tenant-admin-real-oidc-20261209`

## Acceptance scope

The disposable nine-service Compose environment uses local Keycloak-issued OIDC tokens and a PostgreSQL test database. The synthetic workflow verifies:

- TenantAdmin can list, create and update tenant-owned physical FacilitySites.
- A new Branch can be associated with the same Tenant's existing Hospital CareFacility and promoted to primary; the prior primary association remains, demoted.
- PostgreSQL assertions verify the site parent, tenant ownership, CareFacility association and exactly-one-primary invariant.
- Site codes are unique within a Tenant and parent cycles are rejected.
- Tenant B cannot enumerate Tenant A's site, attach it as a parent, or see it in Tenant B's list.
- FacilityViewer can read sites but cannot create or update them.
- A Hospital-scoped HospitalAdmin cannot use tenant-level site registry operations, despite the endpoint's coarse facility permission.
- The API returns 405 for DELETE because this increment intentionally exposes no physical deletion.

## Security and compatibility boundaries

- No new FacilitySite permission or scope is added to the role catalog.
- Permission and Tenant scope must be present on the same active assignment for this tenant-level configuration operation.
- FacilitySite parentage and CareFacility associations grant no patient, staff, clinical, billing or financial access.
- Existing HospitalId routes and persistence contracts remain unchanged.
- All fixtures are synthetic and run only against the disposable CI PostgreSQL database; no real patient or production tenant data is used.

## Acceptance gate

Do not merge API #219 until exact-head API CI and the matching Local full-stack real-Keycloak/PostgreSQL workflow pass. Browser/UI work is not included in this API-only increment.
