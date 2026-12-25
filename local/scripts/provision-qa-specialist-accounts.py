#!/usr/bin/env python3
"""Provision dedicated least-privilege synthetic QA specialist accounts in HeapCare.Local.

Uses ONLY supported Keycloak Admin API and HeapCare REST APIs (no direct DB permission writes,
no blanket permissions added to HospitalAdmin). Temporary OIDC direct-grant client is deleted
in a finally block so Keycloak's production-like PKCE client posture is never weakened.

Usage:
    QA_SPECIALIST_PASSWORD='...' python3 local/scripts/provision-qa-specialist-accounts.py
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

LOCAL_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = LOCAL_ROOT / ".env"
KEYCLOAK_ADMIN = "http://localhost:8082"
KEYCLOAK_ISSUER_BASE = "http://keycloak.localhost:8082"
REALM = "compilecare"
API = "http://localhost:8081"
TEMP_CLIENT_ID = "heapcare-qa-provisioner"

# Synthetic CI Tenant A / Hospital A Renamed (from local seeded environment)
TENANT_A_ID = os.environ.get("QA_TENANT_ID", "7ad55c95-6bfc-4af8-983f-9e838c71ab22")
HOSPITAL_A_ID = os.environ.get("QA_HOSPITAL_ID", "d8e2f828-c526-4820-96d8-79ce774be713")

# Least-privilege synthetic specialist roles (no blanket HospitalAdmin grants)
SPECIALIST_SPECS: list[dict[str, Any]] = [
    {
        "username": "qa.ipd.coord",
        "roleName": "QA IPD Coordinator",
        "description": "Least-privilege synthetic QA role for M06 IPD admission and bed operational workflows.",
        "permissions": ["facility.read", "inpatient.read", "inpatient.admit", "inpatient.bed.assign", "inpatient.bed.transfer", "inpatient.discharge"],
        "positiveEndpoint": f"/api/v1/hospitals/{HOSPITAL_A_ID}/ipd/admissions",
        "negativeEndpoint": f"/api/v1/hospitals/{HOSPITAL_A_ID}/pharmacy/inventory/lots",
    },
    {
        "username": "qa.nurse",
        "roleName": "QA Ward Nurse",
        "description": "Least-privilege synthetic QA role for M09 Nursing care plans, observations and MAR.",
        "permissions": ["facility.read", "patient.identity.read", "nursing.care.read", "nursing.care.manage", "nursing.mar.manage"],
        "positiveEndpoint": f"/api/v1/hospitals/{HOSPITAL_A_ID}/nursing/census",
        "negativeEndpoint": f"/api/v1/hospitals/{HOSPITAL_A_ID}/billing/service-items",
    },
    {
        "username": "qa.pharmacist",
        "roleName": "QA Pharmacist",
        "description": "Least-privilege synthetic QA role for M14 Pharmacy hand-off, FEFO dispensing and inventory.",
        "permissions": ["facility.read", "patient.identity.read", "pharmacy.prescription.read", "pharmacy.prescription.manage", "pharmacy.dispense.manage", "pharmacy.inventory.read"],
        "positiveEndpoint": f"/api/v1/hospitals/{HOSPITAL_A_ID}/pharmacy/inventory/lots",
        "negativeEndpoint": f"/api/v1/hospitals/{HOSPITAL_A_ID}/billing/service-items",
    },
    {
        "username": "qa.procurement",
        "roleName": "QA Procurement Officer",
        "description": "Least-privilege synthetic QA role for M20 Vendors, Requisitions, Quotations, POs, GRNs and stock.",
        "permissions": ["facility.read", "procurement.vendor.read", "procurement.vendor.manage", "procurement.requisition.read", "procurement.requisition.manage", "procurement.quotation.read", "procurement.purchase_order.read", "procurement.grn.read", "inventory.stock.read"],
        "positiveEndpoint": f"/api/v1/hospitals/{HOSPITAL_A_ID}/procurement/vendors",
        "negativeEndpoint": f"/api/v1/hospitals/{HOSPITAL_A_ID}/pharmacy/inventory/lots",
    },
    {
        "username": "qa.diagnostics",
        "roleName": "QA Diagnostics Acute Tech",
        "description": "Least-privilege synthetic QA role for M07/M10-M13/M15-M16 ED, OT, ICU, LIS, RIS, Blood Bank and Specialty.",
        "permissions": ["facility.read", "lis.order.read", "ris.order.read", "bloodbank.unit.read", "ed.visit.read", "ot.surgery.read", "icu.stay.read", "specialty.session.read"],
        "positiveEndpoint": f"/api/v1/hospitals/{HOSPITAL_A_ID}/lis/orders",
        "negativeEndpoint": f"/api/v1/hospitals/{HOSPITAL_A_ID}/billing/service-items",
    },
    {
        "username": "qa.enterprise",
        "roleName": "QA Enterprise Ops",
        "description": "Least-privilege synthetic QA role for M18-M19, M26-M29 Insurance, GL, Quality, Safety, Legal and KPIs.",
        "permissions": ["facility.read", "insurance.claim.manage", "accounting.ledger.manage", "quality.nabh.manage", "safety.incident.manage", "legal.mlc.manage", "analytics.kpi.read"],
        "positiveEndpoint": f"/api/v1/hospitals/{HOSPITAL_A_ID}/analytics/kpis",
        "negativeEndpoint": f"/api/v1/hospitals/{HOSPITAL_A_ID}/pharmacy/inventory/lots",
    },
    {
        "username": "qa.governance",
        "roleName": "QA Privacy Governance Reviewer",
        "description": "Least-privilege synthetic QA role for M31-M32 Security access reviews, privacy consent and DSRs.",
        "permissions": ["facility.read", "audit.read", "security.access_review.manage", "privacy.consent.manage", "privacy.dsr.manage"],
        "positiveEndpoint": f"/api/v1/governance/hospitals/{HOSPITAL_A_ID}/consents",
        "negativeEndpoint": f"/api/v1/hospitals/{HOSPITAL_A_ID}/pharmacy/inventory/lots",
    },
]


def read_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k, v = s.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def http_json(method: str, url: str, headers: dict[str, str] | None = None, body: Any = None, form: dict[str, str] | None = None) -> tuple[int, Any]:
    hdrs = dict(headers or {})
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw.strip() else None)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw.strip() else None
        except Exception:
            parsed = raw
        return e.code, parsed


def main() -> int:
    env = read_env(ENV_FILE)
    kc_admin_pass = env.get("KEYCLOAK_ADMIN_PASSWORD", "")
    admin_user = os.environ.get("QA_ADMIN_USERNAME", "dev.admin")
    admin_pass = os.environ.get("QA_ADMIN_PASSWORD", "HeapCareDev@2026!")
    spec_pass = os.environ.get("QA_SPECIALIST_PASSWORD", "HeapCareDev@2026!")
    if not kc_admin_pass:
        print("ERROR: KEYCLOAK_ADMIN_PASSWORD missing in local/.env", file=sys.stderr)
        return 1

    # 1. Keycloak master admin token
    st, tok = http_json("POST", f"{KEYCLOAK_ADMIN}/realms/master/protocol/openid-connect/token", form={
        "client_id": "admin-cli",
        "username": env.get("KEYCLOAK_ADMIN", "admin"),
        "password": kc_admin_pass,
        "grant_type": "password",
    })
    if st != 200 or not tok:
        print(f"ERROR: Keycloak admin login failed ({st}): {tok}", file=sys.stderr)
        return 1
    kc_hdr = {"Authorization": f"Bearer {tok['access_token']}"}

    temp_client_uuid = None
    try:
        # 2. Ensure temporary direct-grant client exists (deleted in finally)
        st, existing = http_json("GET", f"{KEYCLOAK_ADMIN}/admin/realms/{REALM}/clients?clientId={TEMP_CLIENT_ID}", kc_hdr)
        if existing:
            temp_client_uuid = existing[0]["id"]
        else:
            st, _ = http_json("POST", f"{KEYCLOAK_ADMIN}/admin/realms/{REALM}/clients", kc_hdr, body={
                "clientId": TEMP_CLIENT_ID,
                "enabled": True,
                "publicClient": True,
                "directAccessGrantsEnabled": True,
                "standardFlowEnabled": False,
                "protocol": "openid-connect",
                "defaultClientScopes": ["basic", "profile", "email", "compilecare-api-audience"],
                "protocolMappers": [{
                    "name": "compilecare-api-audience",
                    "protocol": "openid-connect",
                    "protocolMapper": "oidc-audience-mapper",
                    "consentRequired": False,
                    "config": {
                        "included.custom.audience": "compilecare-api",
                        "id.token.claim": "false",
                        "access.token.claim": "true",
                    },
                }],
            })
            if st not in (200, 201):
                print(f"ERROR: Create temp client failed ({st})", file=sys.stderr)
                return 1
            _, created = http_json("GET", f"{KEYCLOAK_ADMIN}/admin/realms/{REALM}/clients?clientId={TEMP_CLIENT_ID}", kc_hdr)
            temp_client_uuid = created[0]["id"]

        # 3. Get dev.admin real OIDC access token via exact issuer URL
        def user_token(u: str, p: str) -> str:
            s, r = http_json(
                "POST",
                f"{KEYCLOAK_ISSUER_BASE}/realms/{REALM}/protocol/openid-connect/token",
                form={
                    "client_id": TEMP_CLIENT_ID,
                    "username": u,
                    "password": p,
                    "grant_type": "password",
                    "scope": "openid profile",
                },
            )
            if s != 200:
                raise RuntimeError(f"Token failed for {u}: {s} {r}")
            return r["access_token"]

        admin_tok = user_token(admin_user, admin_pass)
        api_hdr = {"Authorization": f"Bearer {admin_tok}", "X-Tenant-Id": TENANT_A_ID}

        # Check assignable permissions (handle both list and wrapped object responses)
        st, perm_list = http_json("GET", f"{API}/api/v1/tenant/roles/permissions", api_hdr)
        if st != 200:
            print(f"ERROR: GET /api/v1/tenant/roles/permissions returned {st}: {perm_list}", file=sys.stderr)
            return 1
        raw_perms = perm_list if isinstance(perm_list, list) else (
            (perm_list or {}).get("items") or (perm_list or {}).get("permissions") or []
        )
        assignable = {x["code"] for x in raw_perms if isinstance(x, dict) and x.get("isAssignable", True)}
        print(f"API returned {len(assignable)} assignable permissions for {admin_user} (HTTP {st}).")

        # Existing roles
        _, role_resp = http_json("GET", f"{API}/api/v1/tenant/roles", api_hdr)
        existing_roles = {r["name"]: r for r in (role_resp if isinstance(role_resp, list) else (role_resp or {}).get("items", []))}

        report: list[dict[str, Any]] = []
        issuer = f"{KEYCLOAK_ISSUER_BASE}/realms/{REALM}"

        for spec in SPECIALIST_SPECS:
            uname = spec["username"]
            rname = spec["roleName"]
            valid_perms = [p for p in spec["permissions"] if p in assignable]
            skipped_perms = [p for p in spec["permissions"] if p not in assignable]

            # Ensure Keycloak user exists
            _, ulist = http_json("GET", f"{KEYCLOAK_ADMIN}/admin/realms/{REALM}/users?username={uname}&exact=true", kc_hdr)
            if ulist:
                uid = ulist[0]["id"]
            else:
                st, _ = http_json("POST", f"{KEYCLOAK_ADMIN}/admin/realms/{REALM}/users", kc_hdr, body={
                    "username": uname,
                    "enabled": True,
                    "email": f"{uname}@qa.heapcare.local",
                    "firstName": "QA",
                    "lastName": rname.replace("QA ", ""),
                    "emailVerified": True,
                    "credentials": [{"type": "password", "value": spec_pass, "temporary": False}],
                })
                if st not in (200, 201):
                    report.append({"username": uname, "status": f"KC_CREATE_FAILED:{st}"})
                    continue
                _, ulist = http_json("GET", f"{KEYCLOAK_ADMIN}/admin/realms/{REALM}/users?username={uname}&exact=true", kc_hdr)
                uid = ulist[0]["id"]

            # Ensure custom role exists AND updates permissions if definitions changed
            role_obj = existing_roles.get(rname)
            if not role_obj and valid_perms:
                st, created_role = http_json("POST", f"{API}/api/v1/tenant/roles", api_hdr, body={
                    "name": rname,
                    "description": spec["description"],
                    "permissionCodes": valid_perms,
                    "reason": "DEF-QA-001 least-privilege synthetic QA role provisioning.",
                })
                if st in (200, 201) and isinstance(created_role, dict):
                    role_obj = created_role
                    existing_roles[rname] = role_obj
                else:
                    report.append({"username": uname, "role": rname, "roleCreateStatus": st, "roleCreateError": created_role, "skippedPerms": skipped_perms})
                    continue
            elif role_obj and valid_perms:
                current_perms = set(role_obj.get("permissionCodes") or [])
                if set(valid_perms) != current_perms:
                    st, updated_role = http_json("PUT", f"{API}/api/v1/tenant/roles/{role_obj['id']}", api_hdr, body={
                        "name": rname,
                        "description": spec["description"],
                        "permissionCodes": valid_perms,
                        "reason": "Sync least-privilege synthetic QA role permissions after delegation update.",
                    })
                    if st == 200 and isinstance(updated_role, dict):
                        role_obj = updated_role
                        existing_roles[rname] = role_obj

            if not role_obj:
                report.append({"username": uname, "role": rname, "status": "NO_ASSIGNABLE_PERMS", "skippedPerms": skipped_perms})
                continue

            # Ensure membership exists
            st, m_resp = http_json("POST", f"{API}/api/v1/tenant/memberships", api_hdr, body={
                "issuer": issuer,
                "subject": uid,
                "role": role_obj["code"],
                "scopes": [{"scopeType": "Hospital", "hospitalId": HOSPITAL_A_ID, "departmentId": None}],
                "reason": "DEF-QA-001 dedicated synthetic QA specialist membership.",
            })
            if st in (200, 201):
                membership_status = f"CREATED:{st}"
            else:
                membership_status = f"EXISTING_OR_REJECTED:{st}"

            # Live positive + negative API authorization check with the specialist's own token
            s_tok = user_token(uname, spec_pass)
            s_hdr = {"Authorization": f"Bearer {s_tok}", "X-Tenant-Id": TENANT_A_ID}
            pos_st, pos_body = http_json("GET", f"{API}{spec['positiveEndpoint']}", s_hdr)
            neg_st, _ = http_json("GET", f"{API}{spec['negativeEndpoint']}", s_hdr)
            report.append({
                "username": uname,
                "role": rname,
                "roleCode": role_obj["code"],
                "assignedPerms": valid_perms,
                "skippedPerms": skipped_perms,
                "membership": membership_status,
                "positiveCheck": {"endpoint": spec["positiveEndpoint"], "status": pos_st, **({"detail": pos_body.get("detail") if isinstance(pos_body, dict) else str(pos_body)[:160]} if pos_st >= 400 else {})},
                "negativeCheck": {"endpoint": spec["negativeEndpoint"], "status": neg_st},
            })

        print(json.dumps(report, indent=2))
        return 0
    finally:
        if temp_client_uuid:
            http_json("DELETE", f"{KEYCLOAK_ADMIN}/admin/realms/{REALM}/clients/{temp_client_uuid}", kc_hdr)
            print("Cleaned up temporary Keycloak client.")


if __name__ == "__main__":
    raise SystemExit(main())
