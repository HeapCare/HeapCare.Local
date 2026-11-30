# Appointment provider-filter permission fix — Local integrated replay

## Purpose

Replay the merged appointment-search flow using the latest HeapCare API and Web main branches after Web PR #149. The previous date-range integrated run used Web PR #148 and therefore did not include the later permission correction for provider-directory access.

This is synthetic-data integration evidence. It is not production, clinical, privacy/legal or WCAG certification.

## Exact cross-repository revisions expected at workflow checkout

- HeapCare.Local: this pull-request merge ref (the Local workflow checks out its PR revision).
- HeapCare.Api main: `f9a470d808d76258d688264f9a78130a9e838fb1`.
- HeapCare.Web main: `f06bf3357cf494bb4abd7791340d473fa4f8e2b5` (Web PR #149).
- HeapCare.Observability main: `84bc2ec84de9a1378ac376491d6f6e38dfdcabb6`.

The Local workflow checks out current `main` for API, Web and Observability. Record the exact SHAs printed by the workflow; if any expected revision differs, evaluate the actual tested revision rather than assuming this plan's expected SHA was used.

## Behavior under replay

1. The nine-service local Compose stack starts with ephemeral CI-only credentials and reaches readiness.
2. Real Keycloak OIDC Authorization Code + PKCE identities are used. Mocked authentication is not a substitute.
3. Persisted tenant membership and selected Hospital/Department authorization remain enforced for appointment search.
4. The PatientRegistrar keyboard journey uses the inclusive From/To local-date controls and verifies the authenticated API request contains the exact `fromDate` and `toDate` query values.
5. The provider filter remains a narrowing predicate inside the already-authorized appointment list; it does not introduce an independent provider-discovery API or broaden appointment visibility.
6. The appointment list continues to avoid patient name, MRN, DOB and clinical content.
7. The full existing Chromium real-OIDC suite, authenticated six-role Firefox/WebKit baselines, PostgreSQL backup/isolated restore and cleanup checks complete.

## Permission-specific regression scope

Web PR #149 corrects the provider selector's UI gating:

- The provider directory may be read when the caller has existing `staff.read` **or** `availability.manage`.
- The appointment provider filter is available when either existing permission permits the directory read.
- Availability publication controls remain exclusive to `availability.manage`.
- Users with neither permission do not receive the provider directory or provider filter.

Web PR #149 adds a focused component regression test for a staff reader without availability publishing. The Local integrated replay checks the merged Web build in the real Keycloak/PostgreSQL topology; it does not by itself prove every custom permission combination unless the Local fixture explicitly provisions that combination. Keep the Web #149 exact-head CI evidence as the permission-combination regression evidence.

## Security and product boundaries

- Synthetic Local CI identities and data only.
- Keep existing `appointment.read`, `staff.read` and `availability.manage` policies; no role grants or API authorization changes.
- A provider ID only narrows an appointment list already authorized for the caller's tenant, hospital and department.
- Do not add patient identity, patient-wise ledger, cross-hospital discovery, clinical note visibility or IPD permissions.
- Patient identity and billing-ledger scope remain gated by HeapCare.Doc #254.
- Automated browser assertions remain regression evidence, not manual WCAG 2.2 AA acceptance; that remains open under HeapCare.Doc #201.

## Evidence record

Pending this pull request's Local tooling validation and full nine-service Docker/API telemetry workflow. Before merging, record:
- Workflow run URL and both job results.
- Exact Local/API/Web/Observability SHAs.
- Real-Keycloak Chromium pass count and Firefox/WebKit baseline counts.
- PostgreSQL application-table restore count and row-count match.
- Successful cleanup of containers, network, volumes and CI-only credentials.

Do not mark the replay passed until both required jobs succeed on the exact revisions recorded above.
