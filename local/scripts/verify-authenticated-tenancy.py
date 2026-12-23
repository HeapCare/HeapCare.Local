#!/usr/bin/env python3
"""CI-only real-Keycloak and PostgreSQL multi-tenant acceptance test.

This test deliberately uses an ephemeral Compose stack and a temporary Keycloak
client with the password grant enabled. It does not modify the production
compilecare-web client or production identity-provider settings.
"""

from __future__ import annotations

import base64
import json
import os
import secrets
import subprocess
import time
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

LOCAL_ROOT = Path(__file__).resolve().parents[1]
ENV_FILE = LOCAL_ROOT / ".env"
KEYCLOAK = "http://keycloak.localhost:8082"
REALM = "compilecare"
API = "http://localhost:8081"
CI_CLIENT_ID = "heapcare-ci-acceptance"


def read_env(path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            result[key.strip()] = value.strip().strip('"').strip("'")
    return result


def decode_jwt_payload(token: str) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 3:
        raise RuntimeError("Keycloak returned a token that is not a JWT.")
    encoded = parts[1] + "=" * (-len(parts[1]) % 4)
    return json.loads(base64.urlsafe_b64decode(encoded.encode("ascii")))


def request(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    payload: Any = None,
    form: dict[str, str] | None = None,
    token: str | None = None,
) -> tuple[int, Any, dict[str, str]]:
    headers = {"Accept": "application/json"}
    data = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(
        base_url.rstrip("/") + path,
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            raw = response.read()
            content_type = response.headers.get("Content-Type", "")
            body = json.loads(raw) if raw and "json" in content_type else raw.decode("utf-8", errors="replace")
            return response.status, body, dict(response.headers.items())
    except urllib.error.HTTPError as error:
        raw = error.read()
        content_type = error.headers.get("Content-Type", "")
        body = json.loads(raw) if raw and "json" in content_type else raw.decode("utf-8", errors="replace")
        return error.code, body, dict(error.headers.items())


def require_status(
    action: str,
    result: tuple[int, Any, dict[str, str]],
    expected: int,
) -> Any:
    status, body, _ = result
    if status != expected:
        raise AssertionError(
            f"{action}: expected HTTP {expected}, received HTTP {status}; response={body!r}"
        )
    return body


class KeycloakAdmin:
    def __init__(self, base_url: str, token: str):
        self.base_url = base_url.rstrip("/")
        self.token = token

    def call(self, method: str, path: str, payload: Any = None) -> tuple[int, Any, dict[str, str]]:
        return request(self.base_url, path, method=method, payload=payload, token=self.token)


class Api:
    def __init__(self, base_url: str):
        self.base_url = base_url.rstrip("/")

    def call(
        self,
        method: str,
        path: str,
        token: str,
        tenant_id: str | None = None,
        payload: Any = None,
    ) -> tuple[int, Any, dict[str, str]]:
        headers = {"Authorization": f"Bearer {token}"}
        if tenant_id is not None:
            headers["X-Tenant-ID"] = tenant_id
        return self._request(method, path, headers, payload)

    def _request(
        self,
        method: str,
        path: str,
        headers: dict[str, str],
        payload: Any,
    ) -> tuple[int, Any, dict[str, str]]:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        outgoing = {"Accept": "application/json", **headers}
        if data is not None:
            outgoing["Content-Type"] = "application/json"
        req = urllib.request.Request(
            self.base_url + path, data=data, headers=outgoing, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as response:
                raw = response.read()
                content_type = response.headers.get("Content-Type", "")
                body = json.loads(raw) if raw and "json" in content_type else raw.decode("utf-8", errors="replace")
                return response.status, body, dict(response.headers.items())
        except urllib.error.HTTPError as error:
            raw = error.read()
            content_type = error.headers.get("Content-Type", "")
            body = json.loads(raw) if raw and "json" in content_type else raw.decode("utf-8", errors="replace")
            return error.code, body, dict(error.headers.items())


def admin_access_token(username: str, password: str) -> str:
    result = request(
        KEYCLOAK,
        "/realms/master/protocol/openid-connect/token",
        method="POST",
        form={
            "grant_type": "password",
            "client_id": "admin-cli",
            "username": username,
            "password": password,
        },
    )
    body = require_status("Keycloak master admin login", result, 200)
    token = body.get("access_token")
    if not token:
        raise RuntimeError("Keycloak admin login returned no access token.")
    return token


def create_ci_client(admin: KeycloakAdmin) -> str:
    scopes = require_status(
        "Read HeapCare client scopes",
        admin.call("GET", f"/admin/realms/{REALM}/client-scopes"),
        200,
    )
    audience_scope = next(
        (scope for scope in scopes if scope.get("name") == "compilecare-api-audience"),
        None,
    )
    basic_scope = next(
        (scope for scope in scopes if scope.get("name") == "basic"),
        None,
    )
    profile_scope = next(
        (scope for scope in scopes if scope.get("name") == "profile"),
        None,
    )
    email_scope = next(
        (scope for scope in scopes if scope.get("name") == "email"),
        None,
    )
    if audience_scope is None:
        raise RuntimeError("The HeapCare API audience client scope is missing.")
    if basic_scope is None:
        raise RuntimeError("The Keycloak basic client scope is missing; access tokens require its Subject (sub) mapper.")
    if profile_scope is None or email_scope is None:
        raise RuntimeError("Keycloak profile and email scopes are required for verified invitation acceptance.")

    basic_mappers = require_status(
        "Read Keycloak basic scope protocol mappers",
        admin.call(
            "GET",
            f"/admin/realms/{REALM}/client-scopes/{basic_scope['id']}/protocol-mappers/models",
        ),
        200,
    )
    if not any(
        mapper.get("protocolMapper") == "oidc-sub-mapper"
        and mapper.get("config", {}).get("access.token.claim") == "true"
        for mapper in basic_mappers
    ):
        raise RuntimeError("The Keycloak basic scope is missing its access-token Subject (sub) mapper.")

    for label, scope, expected_claim in (
        ("email", email_scope, "email"),
        ("email_verified", email_scope, "email_verified"),
        ("given_name", profile_scope, "given_name"),
    ):
        mappers = require_status(
            f"Read Keycloak {label} scope protocol mappers",
            admin.call(
                "GET",
                f"/admin/realms/{REALM}/client-scopes/{scope['id']}/protocol-mappers/models",
            ),
            200,
        )
        if not any(
            mapper.get("config", {}).get("claim.name") == expected_claim
            and mapper.get("config", {}).get("access.token.claim") == "true"
            for mapper in mappers
        ):
            raise RuntimeError(
                f"The Keycloak {label} mapper must emit its claim into access tokens."
            )

    status, body, _ = admin.call(
        "POST",
        f"/admin/realms/{REALM}/clients",
        {
            "clientId": CI_CLIENT_ID,
            "name": "HeapCare ephemeral CI acceptance client",
            "enabled": True,
            "protocol": "openid-connect",
            "publicClient": True,
            "standardFlowEnabled": False,
            "implicitFlowEnabled": False,
            "directAccessGrantsEnabled": True,
            "serviceAccountsEnabled": False,
        },
    )
    if status != 201:
        raise AssertionError(
            f"Create temporary Keycloak CI client: expected HTTP 201, received HTTP {status}; response={body!r}"
        )

    clients = require_status(
        "Find temporary Keycloak CI client",
        admin.call(
            "GET",
            f"/admin/realms/{REALM}/clients?clientId={urllib.parse.quote(CI_CLIENT_ID)}",
        ),
        200,
    )
    if len(clients) != 1:
        raise RuntimeError("Expected exactly one temporary CI client in Keycloak.")
    client_uuid = clients[0]["id"]

    for label, scope in (
        ("basic subject", basic_scope),
        ("profile claims", profile_scope),
        ("verified email claims", email_scope),
        ("API audience", audience_scope),
    ):
        require_status(
            f"Assign {label} scope to temporary CI client",
            admin.call(
                "PUT",
                f"/admin/realms/{REALM}/clients/{client_uuid}/default-client-scopes/{scope['id']}",
            ),
            204,
        )
    return client_uuid


def create_user(admin: KeycloakAdmin, username: str, password: str) -> str:
    payload = {
        "username": username,
        "enabled": True,
        "email": f"{username}@heapcare.invalid",
        "emailVerified": True,
        "firstName": "HeapCare",
        "lastName": "CI Acceptance",
        "credentials": [
            {"type": "password", "value": password, "temporary": False}
        ],
    }
    require_status(
        f"Create synthetic Keycloak user {username}",
        admin.call("POST", f"/admin/realms/{REALM}/users", payload),
        201,
    )
    users = require_status(
        f"Find synthetic Keycloak user {username}",
        admin.call(
            "GET",
            f"/admin/realms/{REALM}/users?username={urllib.parse.quote(username)}&exact=true",
        ),
        200,
    )
    if len(users) != 1:
        raise RuntimeError(f"Expected exactly one Keycloak user for {username}.")
    return users[0]["id"]


def user_access_token(username: str, password: str, expected_issuer: str) -> tuple[str, str]:
    result = request(
        KEYCLOAK,
        f"/realms/{REALM}/protocol/openid-connect/token",
        method="POST",
        form={
            "grant_type": "password",
            "client_id": CI_CLIENT_ID,
            "username": username,
            "password": password,
        },
    )
    body = require_status(f"Obtain real Keycloak token for {username}", result, 200)
    token = body.get("access_token")
    if not token:
        raise RuntimeError(f"Keycloak returned no access token for {username}.")

    claims = decode_jwt_payload(token)
    if claims.get("iss") != expected_issuer:
        raise AssertionError(
            f"Keycloak issuer mismatch for {username}: {claims.get('iss')!r}"
        )
    audiences = claims.get("aud", [])
    if isinstance(audiences, str):
        audiences = [audiences]
    if "compilecare-api" not in audiences:
        raise AssertionError(
            f"Keycloak access token for {username} is missing the HeapCare API audience."
        )
    subject = claims.get("sub")
    if not subject:
        raise AssertionError(f"Keycloak access token for {username} has no subject.")
    return token, subject


def create_tenant(api: Api, platform_token: str, name: str, slug: str) -> str:
    body = require_status(
        f"Create {name}",
        api.call(
            "POST",
            "/api/v1/platform/tenants",
            platform_token,
            payload={"name": name, "slug": slug},
        ),
        201,
    )
    return body["id"]


def provision_initial_admin(
    api: Api,
    platform_token: str,
    tenant_id: str,
    issuer: str,
    subject: str,
) -> str:
    body = require_status(
        "Provision initial tenant administrator",
        api.call(
            "POST",
            f"/api/v1/platform/tenants/{tenant_id}/initial-administrator",
            platform_token,
            payload={"issuer": issuer, "subject": subject},
        ),
        201,
    )
    return body["id"]


def set_tenant_active(api: Api, platform_token: str, tenant_id: str) -> None:
    require_status(
        "Activate provisioned tenant",
        api.call("POST", f"/api/v1/platform/tenants/{tenant_id}/activate", platform_token),
        200,
    )


def create_membership(
    api: Api,
    admin_token: str,
    tenant_id: str,
    issuer: str,
    subject: str,
    role: str,
) -> str:
    body = require_status(
        f"Create {role} membership",
        api.call(
            "POST",
            "/api/v1/tenant/memberships",
            admin_token,
            tenant_id,
            {
                "issuer": issuer,
                "subject": subject,
                "role": role,
                "scopes": [{"scopeType": "Tenant"}],
            },
        ),
        201,
    )
    return body["id"]


def create_hospital(api: Api, token: str, tenant_id: str, name: str, code: str) -> str:
    body = require_status(
        f"Create hospital {code}",
        api.call(
            "POST",
            "/api/v1/hospitals",
            token,
            tenant_id,
            {"name": name, "code": code},
        ),
        201,
    )
    return body["id"]


def assert_hospital_operating_facility_mapping(tenant_id: str, hospital_id: str) -> None:
    """Assert a Hospital has exactly one same-tenant operating owner and primary physical site."""
    tenant_sql = str(uuid.UUID(tenant_id))
    hospital_sql = str(uuid.UUID(hospital_id))
    sql = f"""
DO $care_facility_acceptance$
DECLARE
    v_care_facilities integer;
    v_primary_mappings integer;
BEGIN
    SELECT COUNT(*)
      INTO v_care_facilities
      FROM care_facilities AS cf
     WHERE cf."TenantId" = '{tenant_sql}'::uuid
       AND cf."LegacyHospitalId" = '{hospital_sql}'::uuid
       AND cf."Kind" = 'Hospital'
       AND cf."IsActive" IS TRUE;

    IF v_care_facilities <> 1 THEN
        RAISE EXCEPTION 'Expected exactly one Hospital-kind CareFacility for the selected Hospital.';
    END IF;

    SELECT COUNT(*)
      INTO v_primary_mappings
      FROM care_facilities AS cf
      JOIN care_facility_sites AS cfs
        ON cfs."TenantId" = cf."TenantId"
       AND cfs."CareFacilityId" = cf."Id"
       AND cfs."IsPrimary" IS TRUE
      JOIN facility_sites AS fs
        ON fs."TenantId" = cfs."TenantId"
       AND fs."Id" = cfs."FacilitySiteId"
     WHERE cf."TenantId" = '{tenant_sql}'::uuid
       AND cf."LegacyHospitalId" = '{hospital_sql}'::uuid
       AND cfs."FacilitySiteId" = '{hospital_sql}'::uuid
       AND fs."SiteKind" = 'Hospital'
       AND fs."IsActive" IS TRUE;

    IF v_primary_mappings <> 1 THEN
        RAISE EXCEPTION 'Expected exactly one same-tenant primary Hospital FacilitySite mapping.';
    END IF;
END
$care_facility_acceptance$;
"""
    command = [
        "docker", "compose",
        "--project-name", "heapcare-fullstack-ci",
        "--env-file", str(ENV_FILE),
        "-f", str(LOCAL_ROOT / "docker-compose.yml"),
        "-f", str(LOCAL_ROOT / "docker-compose.observability.yml"),
        "exec", "-T", "postgres",
        "psql", "-U", "compilecare", "-d", "compilecare",
        "-v", "ON_ERROR_STOP=1",
        "-c", sql,
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=30)
    if result.returncode != 0:
        safe_error = (result.stderr or result.stdout or "no database output")[-2000:]
        raise RuntimeError(f"Hospital-to-CareFacility compatibility acceptance failed: {safe_error}")


def run_facility_site_registry_acceptance(
    api: Api,
    tokens: dict[str, str],
    subjects: dict[str, str],
    issuer: str,
    tenant_a: str,
    tenant_b: str,
    hospital_a: str,
    hospital_b: str,
    suffix: str,
) -> None:
    """Exercise tenant-owned site registry operations with real Keycloak identities."""
    tenant_a_token = tokens["tenant-a-admin"]
    tenant_b_token = tokens["tenant-b-admin"]

    before = require_status(
        "TenantAdmin lists its tenant's physical site registry",
        api.call("GET", "/api/v1/facility-sites?page=1&pageSize=50", tenant_a_token, tenant_a),
        200,
    )
    if before.get("totalCount") != 1:
        raise AssertionError(
            f"Tenant A should initially contain only its Hospital primary site: {before!r}"
        )

    primary_site = next(
        (site for site in before.get("items", []) if site.get("id") == hospital_a),
        None,
    )
    if primary_site is None:
        raise AssertionError("TenantAdmin cannot see the Hospital's primary FacilitySite mapping.")

    primary_link = next(
        (link for link in primary_site.get("careFacilities", []) if link.get("isPrimary") is True),
        None,
    )
    if primary_link is None or not primary_link.get("careFacilityId"):
        raise AssertionError(f"The Hospital primary CareFacility association is missing: {primary_site!r}")
    care_facility_id = primary_link["careFacilityId"]

    suffix_code = suffix.upper()
    campus = require_status(
        "TenantAdmin creates an East Campus under the Hospital primary site",
        api.call(
            "POST",
            "/api/v1/facility-sites",
            tenant_a_token,
            tenant_a,
            {
                "name": "CI East Campus",
                "code": f"EA-{suffix_code}",
                "siteKind": "Campus",
                "parentSiteId": hospital_a,
                "timeZoneId": "Asia/Kolkata",
                "isActive": True,
            },
        ),
        201,
    )
    campus_id = campus.get("id")
    if (
        not campus_id
        or campus.get("siteKind") != "Campus"
        or campus.get("parentSiteId") != hospital_a
        or campus.get("isActive") is not True
    ):
        raise AssertionError(f"FacilitySite create returned an unexpected Campus: {campus!r}")

    branch = require_status(
        "TenantAdmin creates a North Branch below the Campus",
        api.call(
            "POST",
            "/api/v1/facility-sites",
            tenant_a_token,
            tenant_a,
            {
                "name": "CI North Branch",
                "code": f"NB-{suffix_code}",
                "siteKind": "Branch",
                "parentSiteId": campus_id,
                "timeZoneId": "Asia/Kolkata",
                "isActive": True,
            },
        ),
        201,
    )
    branch_id = branch.get("id")
    if not branch_id or branch.get("parentSiteId") != campus_id:
        raise AssertionError(f"FacilitySite create did not retain the requested parent: {branch!r}")

    duplicate_code = api.call(
        "POST",
        "/api/v1/facility-sites",
        tenant_a_token,
        tenant_a,
        {
            "name": "CI Duplicate Branch Code",
            "code": f"nb-{suffix_code}",
            "siteKind": "Branch",
            "isActive": True,
        },
    )
    require_status(
        "TenantAdmin cannot create a duplicate normalized site code",
        duplicate_code,
        409,
    )

    updated_branch = require_status(
        "TenantAdmin updates a Branch without changing its CareFacility",
        api.call(
            "PUT",
            f"/api/v1/facility-sites/{branch_id}",
            tenant_a_token,
            tenant_a,
            {
                "name": "CI North Branch Updated",
                "code": f"NB2-{suffix_code}",
                "siteKind": "Branch",
                "parentSiteId": campus_id,
                "timeZoneId": "Asia/Kolkata",
                "isActive": True,
            },
        ),
        200,
    )
    if updated_branch.get("name") != "CI North Branch Updated":
        raise AssertionError(f"FacilitySite update did not persist its new name: {updated_branch!r}")

    cyclic_parent = api.call(
        "PUT",
        f"/api/v1/facility-sites/{campus_id}",
        tenant_a_token,
        tenant_a,
        {
            "name": "CI East Campus",
            "code": f"EA-{suffix_code}",
            "siteKind": "Campus",
            "parentSiteId": branch_id,
            "timeZoneId": "Asia/Kolkata",
            "isActive": True,
        },
    )
    require_status(
        "FacilitySite hierarchy rejects moving a parent beneath its descendant",
        cyclic_parent,
        409,
    )

    deactivate_primary = api.call(
        "PUT",
        f"/api/v1/facility-sites/{hospital_a}",
        tenant_a_token,
        tenant_a,
        {
            "name": primary_site["name"],
            "code": primary_site.get("code"),
            "siteKind": "Hospital",
            "parentSiteId": None,
            "timeZoneId": primary_site.get("timeZoneId"),
            "isActive": False,
        },
    )
    require_status(
        "TenantAdmin cannot deactivate the CareFacility primary compatibility site",
        deactivate_primary,
        409,
    )

    independently_named_primary = require_status(
        "TenantAdmin can edit descriptive metadata on an active primary site",
        api.call(
            "PUT",
            f"/api/v1/facility-sites/{hospital_a}",
            tenant_a_token,
            tenant_a,
            {
                "name": "CI Hospital Main Entrance",
                "code": f"MAIN-{suffix_code}",
                "siteKind": "Hospital",
                "parentSiteId": None,
                "timeZoneId": "Asia/Kolkata",
                "isActive": True,
            },
        ),
        200,
    )
    if independently_named_primary.get("name") != "CI Hospital Main Entrance":
        raise AssertionError("The primary site label update was not persisted.")

    require_status(
        "Legacy Hospital update remains available after independent primary-site labeling",
        api.call(
            "PUT",
            f"/api/v1/hospitals/{hospital_a}",
            tenant_a_token,
            tenant_a,
            {"name": "CI Hospital A Renamed", "code": f"A2-{suffix_code}"},
        ),
        200,
    )
    preserved_primary = require_status(
        "Read primary site after legacy Hospital update",
        api.call("GET", f"/api/v1/facility-sites/{hospital_a}", tenant_a_token, tenant_a),
        200,
    )
    if (
        preserved_primary.get("name") != "CI Hospital Main Entrance"
        or preserved_primary.get("code") != f"MAIN-{suffix_code}"
        or preserved_primary.get("siteKind") != "Hospital"
        or preserved_primary.get("isActive") is not True
    ):
        raise AssertionError(
            "Legacy Hospital metadata update overwrote an independently edited primary site: "
            f"{preserved_primary!r}"
        )

    association = require_status(
        "TenantAdmin links the Hospital CareFacility to the additional Branch",
        api.call(
            "POST",
            f"/api/v1/facility-sites/{branch_id}/care-facilities",
            tenant_a_token,
            tenant_a,
            {"careFacilityId": care_facility_id},
        ),
        201,
    )
    if (
        association.get("careFacilityId") != care_facility_id
        or association.get("isPrimary") is not False
    ):
        raise AssertionError(
            f"Additional CareFacility association must remain non-primary: {association!r}"
        )

    duplicate_association = api.call(
        "POST",
        f"/api/v1/facility-sites/{branch_id}/care-facilities",
        tenant_a_token,
        tenant_a,
        {"careFacilityId": care_facility_id},
    )
    require_status(
        "Duplicate CareFacility-to-site associations are rejected",
        duplicate_association,
        409,
    )

    branch_after_link = require_status(
        "Read the additional Branch and its non-primary association",
        api.call("GET", f"/api/v1/facility-sites/{branch_id}", tenant_a_token, tenant_a),
        200,
    )
    branch_links = branch_after_link.get("careFacilities", [])
    if not any(
        item.get("careFacilityId") == care_facility_id and item.get("isPrimary") is False
        for item in branch_links
    ):
        raise AssertionError(
            f"The additional site link was not returned as a non-primary association: {branch_after_link!r}"
        )

    tenant_b_site = require_status(
        "Tenant B TenantAdmin creates a separate site",
        api.call(
            "POST",
            "/api/v1/facility-sites",
            tenant_b_token,
            tenant_b,
            {
                "name": "CI Tenant B Satellite",
                "code": f"TB-{suffix_code}",
                "siteKind": "Branch",
                "parentSiteId": hospital_b,
                "isActive": True,
            },
        ),
        201,
    )
    tenant_b_site_id = tenant_b_site.get("id")
    if not tenant_b_site_id:
        raise AssertionError(f"Tenant B site response has no identifier: {tenant_b_site!r}")

    cross_tenant_read = api.call(
        "GET",
        f"/api/v1/facility-sites/{tenant_b_site_id}",
        tenant_a_token,
        tenant_a,
    )
    require_status(
        "Tenant A cannot read a FacilitySite owned by Tenant B",
        cross_tenant_read,
        404,
    )
    tenant_a_after = require_status(
        "Tenant A site list remains tenant-filtered",
        api.call("GET", "/api/v1/facility-sites?page=1&pageSize=50", tenant_a_token, tenant_a),
        200,
    )
    if any(site.get("id") == tenant_b_site_id for site in tenant_a_after.get("items", [])):
        raise AssertionError("Tenant A FacilitySite listing leaked Tenant B's physical location.")

    tenant_b_after = require_status(
        "Tenant B site list includes its own new site",
        api.call("GET", "/api/v1/facility-sites?page=1&pageSize=50", tenant_b_token, tenant_b),
        200,
    )
    if not any(site.get("id") == tenant_b_site_id for site in tenant_b_after.get("items", [])):
        raise AssertionError("Tenant B cannot read its newly created physical location.")

    # A HospitalAdmin with only one Hospital scope has FacilityRead/FacilityWrite,
    # but may not use the Tenant-owned site registry. This proves the service checks
    # the permission and Tenant scope on the same persisted role assignment.
    hospital_scoped_membership = require_status(
        "TenantAdmin provisions a HospitalAdmin with exactly one Hospital scope for the site denial test",
        api.call(
            "POST",
            "/api/v1/tenant/memberships",
            tenant_a_token,
            tenant_a,
            {
                "issuer": issuer,
                "subject": subjects["site-hospital-admin"],
                "role": "HospitalAdmin",
                "scopes": [{"scopeType": "Hospital", "hospitalId": hospital_a}],
            },
        ),
        201,
    )
    if hospital_scoped_membership.get("scopes") != [
        {"scopeType": "Hospital", "hospitalId": hospital_a, "departmentId": None}
    ]:
        raise AssertionError(
            "The site-registry negative test identity must be Hospital-scoped only: "
            f"{hospital_scoped_membership!r}"
        )

    expect_api_status(
        "Hospital-scoped HospitalAdmin cannot list the tenant-wide FacilitySite registry",
        api,
        "GET",
        "/api/v1/facility-sites",
        tokens["site-hospital-admin"],
        tenant_a,
        403,
    )
    expect_api_status(
        "Hospital-scoped HospitalAdmin cannot create a tenant-wide FacilitySite",
        api,
        "POST",
        "/api/v1/facility-sites",
        tokens["site-hospital-admin"],
        tenant_a,
        403,
        {
            "name": "CI Hospital Scoped Write Must Be Denied",
            "code": f"DENIED-{suffix_code}",
            "siteKind": "Branch",
            "parentSiteId": None,
            "isActive": True,
        },
    )

    delete_attempt = api.call(
        "DELETE",
        f"/api/v1/facility-sites/{branch_id}",
        tenant_a_token,
        tenant_a,
    )
    if delete_attempt[0] not in {404, 405}:
        raise AssertionError(
            "The initial site-registry increment must not expose physical deletion: "
            f"received HTTP {delete_attempt[0]}."
        )

    tenant_admin_contexts_after = require_status(
        "Verify site administration does not change TenantAdmin grants",
        api.call(
            "GET",
            "/api/v1/me/tenant-contexts?page=1&pageSize=50",
            tenant_a_token,
        ),
        200,
    )
    tenant_a_context = next(
        (item for item in tenant_admin_contexts_after.get("items", []) if item.get("tenantId") == tenant_a),
        None,
    )
    expected_permissions = {
        "facility.read",
        "facility.write",
        "membership.manage",
        "membership.role.assign.nonclinical-system",
    }
    if (
        tenant_a_context is None
        or tenant_a_context.get("role") != "TenantAdmin"
        or set(tenant_a_context.get("permissions", [])) != expected_permissions
    ):
        raise AssertionError(
            "FacilitySite registry administration changed the TenantAdmin permission set: "
            f"{tenant_a_context!r}"
        )

    print(
        "Verified TenantAdmin FacilitySite list/create/update/link, parent-cycle and primary-site guards, "
        "tenant isolation, Hospital-only scope denial and no-delete/no-permission-expansion boundaries."
    )


def run_procurement_vendor_registry_acceptance(
    api: Api,
    tokens: dict[str, str],
    subjects: dict[str, str],
    issuer: str,
    tenant_id: str,
    hospital_a: str,
    hospital_b: str,
    suffix: str,
) -> dict[str, str]:
    """Verify HospitalAdmin-only vendor delegation and real OIDC hospital isolation."""
    roles_path = "/api/v1/tenant/roles"
    vendor_permissions = ["procurement.vendor.read", "procurement.vendor.manage"]

    custom_role = require_status(
        "HospitalAdmin creates an explicit custom role for vendor master access",
        api.call(
            "POST",
            roles_path,
            tokens["shared"],
            tenant_id,
            {
                "name": "CI Hospital Procurement Vendor Manager",
                "description": "Synthetic-only hospital-scoped vendor directory permission fixture.",
                "permissionCodes": vendor_permissions,
                "reason": "Verify explicit HospitalAdmin delegation of procurement vendor permissions.",
            },
        ),
        201,
    )
    if (
        custom_role.get("isSystem") is not False
        or set(custom_role.get("permissionCodes", [])) != set(vendor_permissions)
    ):
        raise AssertionError(f"Unexpected procurement vendor custom-role response: {custom_role!r}")

    membership = require_status(
        "HospitalAdmin creates a separate vendor operator membership scoped to Hospital A",
        api.call(
            "POST",
            "/api/v1/tenant/memberships",
            tokens["shared"],
            tenant_id,
            {
                "issuer": issuer,
                "subject": subjects["vendor-manager"],
                "role": "FacilityViewer",
                "scopes": [{"scopeType": "Hospital", "hospitalId": hospital_a}],
            },
        ),
        201,
    )
    membership_id = membership.get("id")
    if not membership_id:
        raise AssertionError("The vendor operator membership returned no ID.")

    assignment = require_status(
        "HospitalAdmin assigns the vendor custom role only to Hospital A",
        api.call(
            "POST",
            f"/api/v1/tenant/memberships/{membership_id}/role-assignments",
            tokens["shared"],
            tenant_id,
            {
                "roleCode": custom_role["code"],
                "scopes": [{"scopeType": "Hospital", "hospitalId": hospital_a}],
                "effectiveFromUtc": None,
                "effectiveUntilUtc": None,
                "reason": "Assign the vendor directory operator only to Hospital A.",
            },
        ),
        201,
    )
    if assignment.get("status") != "Active" or not any(
        scope.get("scopeType") == "Hospital" and scope.get("hospitalId") == hospital_a
        for scope in assignment.get("scopes", [])
    ):
        raise AssertionError(f"Vendor operator assignment is not active and Hospital A scoped: {assignment!r}")

    context = require_status(
        "Vendor manager reads its persisted Keycloak tenant context",
        api.call(
            "GET",
            "/api/v1/me/tenant-contexts?page=1&pageSize=50",
            tokens["vendor-manager"],
            tenant_id,
        ),
        200,
    )
    vendor_context = next(
        (item for item in context.get("items", []) if item.get("tenantId") == tenant_id),
        None,
    )
    vendor_assignment = next(
        (
            item for item in (vendor_context or {}).get("roleAssignments", [])
            if item.get("status") == "Active"
            and set(vendor_permissions).issubset(set(item.get("permissions", [])))
            and any(
                scope.get("scopeType") == "Hospital"
                and scope.get("hospitalId") == hospital_a
                for scope in item.get("scopes", [])
            )
        ),
        None,
    )
    if vendor_assignment is None:
        raise AssertionError(
            "Vendor manager tenant context is missing one active Hospital-A-scoped role assignment "
            f"containing both explicit vendor permissions: {vendor_context!r}"
        )

    collection = f"/api/v1/hospitals/{hospital_a}/procurement/vendors"
    expect_api_status(
        "Baseline HospitalAdmin cannot read the vendor directory by default",
        api, "GET", collection, tokens["shared"], tenant_id, 403
    )
    expect_api_status(
        "Baseline HospitalAdmin cannot create vendors by default",
        api, "POST", collection, tokens["shared"], tenant_id, 403,
        {
            "code": f"DENIED-{suffix.upper()}",
            "name": "Must Not Be Created",
            "category": "Synthetic supplies",
            "isActive": True,
        },
    )
    expect_api_status(
        "TenantAdmin cannot read hospital vendor records by default",
        api, "GET", collection, tokens["tenant-a-admin"], tenant_id, 403
    )

    vendor_code = f"CI-VENDOR-{suffix.upper()}"
    vendor_name = "CI Vendor Registry"
    created = require_status(
        "Hospital-A-scoped vendor manager creates a synthetic vendor",
        api.call(
            "POST",
            collection,
            tokens["vendor-manager"],
            tenant_id,
            {
                "code": vendor_code.lower(),
                "name": vendor_name,
                "category": "Medical supplies",
                "isActive": True,
            },
        ),
        201,
    )
    vendor_id = created.get("id")
    if not vendor_id or created.get("code") != vendor_code:
        raise AssertionError(f"Vendor create did not normalize and persist its code: {created!r}")

    listed = require_status(
        "Hospital-A-scoped vendor manager searches its vendor directory",
        api.call(
            "GET",
            collection + "?query=CI-VENDOR&page=1&pageSize=10",
            tokens["vendor-manager"],
            tenant_id,
        ),
        200,
    )
    if (
        listed.get("totalCount") != 1
        or not any(item.get("id") == vendor_id for item in listed.get("items", []))
    ):
        raise AssertionError(f"Vendor search returned an unexpected hospital-scoped page: {listed!r}")

    expect_api_status(
        "Hospital-A vendor code uniqueness rejects a duplicate",
        api, "POST", collection, tokens["vendor-manager"], tenant_id, 409,
        {
            "code": vendor_code,
            "name": "Duplicate vendor",
            "category": "Medical supplies",
            "isActive": True,
        },
    )
    expect_api_status(
        "Vendor validation rejects a blank code",
        api, "POST", collection, tokens["vendor-manager"], tenant_id, 400,
        {"code": " ", "name": "Invalid vendor", "category": "Other", "isActive": True},
    )

    updated = require_status(
        "Vendor manager changes the active state of its Hospital A vendor",
        api.call(
            "PUT",
            collection + f"/{vendor_id}",
            tokens["vendor-manager"],
            tenant_id,
            {
                "code": vendor_code,
                "name": vendor_name,
                "category": "Medical supplies",
                "isActive": False,
            },
        ),
        200,
    )
    if updated.get("isActive") is not False:
        raise AssertionError(f"Vendor active state did not persist: {updated!r}")

    expect_api_status(
        "Hospital-A vendor manager cannot read sibling Hospital B vendor records",
        api, "GET",
        f"/api/v1/hospitals/{hospital_b}/procurement/vendors",
        tokens["vendor-manager"], tenant_id, 404
    )
    expect_api_status(
        "Hospital-A vendor manager cannot create records in sibling Hospital B",
        api, "POST",
        f"/api/v1/hospitals/{hospital_b}/procurement/vendors",
        tokens["vendor-manager"], tenant_id, 404,
        {
            "code": f"CROSS-{suffix.upper()}",
            "name": "Cross-hospital denial",
            "category": "Synthetic supplies",
            "isActive": True,
        },
    )

    tenant_admin_attempt = api.call(
        "POST",
        roles_path,
        tokens["tenant-a-admin"],
        tenant_id,
        {
            "name": "CI TenantAdmin vendor escalation attempt",
            "description": "TenantAdmin must not delegate hospital procurement vendor access.",
            "permissionCodes": vendor_permissions,
            "reason": "Verify procurement vendor delegation remains HospitalAdmin-only.",
        },
    )
    require_status("TenantAdmin cannot define a vendor permission role", tenant_admin_attempt, 403)

    print(
        "Verified real-Keycloak HospitalAdmin-only vendor delegation, Hospital A scoped create/search/update, "
        "audit-ready custom role, baseline and TenantAdmin denial, and sibling-hospital isolation."
    )
    return {"vendorCode": vendor_code, "vendorName": vendor_name}


def create_department(api: Api, token: str, tenant_id: str, hospital_id: str, name: str, code: str) -> str:
    body = require_status(
        f"Create department {code}",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_id}/departments",
            token,
            tenant_id,
            {"name": name, "code": code},
        ),
        201,
    )
    return body["id"]


def expect_api_status(
    action: str,
    api: Api,
    method: str,
    path: str,
    token: str,
    tenant_id: str | None,
    expected: int,
    payload: Any = None,
) -> Any:
    return require_status(
        action,
        api.call(method, path, token, tenant_id, payload),
        expected,
    )



def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def seed_verified_clinician_for_ci(
    tenant_id: str,
    hospital_id: str,
    department_id: str,
    issuer: str,
    clinician_subject: str,
    requester_subject: str,
    reviewer_subject: str,
    suffix: str,
) -> str:
    """Seed a synthetic reviewed clinician only in the ephemeral CI database.

    The browser E2E needs one genuine OIDC ClinicalUser identity that has a
    separately reviewed staff link, verified credential and active scoped
    capabilities. A second unverified ClinicalUser is kept for the deny path.
    """
    values = {
        "tenant_id": tenant_id,
        "hospital_id": hospital_id,
        "department_id": department_id,
        "issuer": issuer,
        "clinician_subject": clinician_subject,
        "requester_subject": requester_subject,
        "reviewer_subject": reviewer_subject,
        "suffix": suffix,
    }
    for name, value in values.items():
        if not isinstance(value, str) or not value:
            raise ValueError(f"Missing synthetic clinician seed value: {name}")

    tenant_sql = _sql_literal(tenant_id)
    hospital_sql = _sql_literal(hospital_id)
    department_sql = _sql_literal(department_id)
    issuer_sql = _sql_literal(issuer)
    clinician_sql = _sql_literal(clinician_subject)
    requester_sql = _sql_literal(requester_subject)
    reviewer_sql = _sql_literal(reviewer_subject)
    staff_code_sql = _sql_literal(f"CI-DOC-{suffix.upper()}")
    evidence_ref_sql = _sql_literal(f"ci-verified-credential-{suffix}")
    reason_sql = _sql_literal("ci_verified_clinician_fixture")
    sql = f"""
DO $heapcare_ci$
DECLARE
    v_user_identity_id uuid;
    v_staff_profile_id uuid := gen_random_uuid();
    v_now timestamptz := now();
BEGIN
    SELECT "Id"
      INTO v_user_identity_id
      FROM user_identities
     WHERE "Issuer" = {issuer_sql}
       AND "Subject" = {clinician_sql};

    IF v_user_identity_id IS NULL THEN
        RAISE EXCEPTION 'Synthetic clinician OIDC identity was not provisioned';
    END IF;

    INSERT INTO staff_profiles (
        "Id", "StaffCode", "GivenName", "MiddleName", "FamilyName",
        "ProviderDesignation", "IsActive", "TenantId",
        "CreatedAtUtc", "UpdatedAtUtc", "Version"
    )
    VALUES (
        v_staff_profile_id, {staff_code_sql}, 'CI', 'Verified',
        'Clinician', 'Consultant', TRUE, {tenant_sql}::uuid,
        v_now, v_now, gen_random_uuid()
    );

    INSERT INTO staff_assignments (
        "Id", "StaffProfileId", "HospitalId", "DepartmentId",
        "EffectiveFrom", "EffectiveTo", "IsActive", "TenantId",
        "CreatedAtUtc", "UpdatedAtUtc", "Version"
    )
    VALUES (
        gen_random_uuid(), v_staff_profile_id, {hospital_sql}::uuid,
        {department_sql}::uuid, current_date - 30, current_date + 365,
        TRUE, {tenant_sql}::uuid, v_now, v_now, gen_random_uuid()
    );

    INSERT INTO staff_identity_links (
        "Id", "StaffProfileId", "UserIdentityId", "Status",
        "RequestedAtUtc", "RequestedByIssuer", "RequestedBySubject",
        "ApprovedAtUtc", "ApprovedByIssuer", "ApprovedBySubject",
        "RevokedAtUtc", "RevokedByIssuer", "RevokedBySubject", "ReasonCode",
        "TenantId", "CreatedAtUtc", "UpdatedAtUtc", "Version"
    )
    VALUES (
        gen_random_uuid(), v_staff_profile_id, v_user_identity_id, 'Active',
        v_now, {issuer_sql}, {requester_sql},
        v_now, {issuer_sql}, {reviewer_sql},
        NULL, NULL, NULL, {reason_sql},
        {tenant_sql}::uuid, v_now, v_now, gen_random_uuid()
    );

    INSERT INTO professional_credential_evidence (
        "Id", "StaffProfileId", "EvidenceReference", "EvidenceType",
        "IssuingAuthority", "Status", "ValidFrom", "ValidUntil",
        "RegisteredAtUtc", "RegisteredByIssuer", "RegisteredBySubject",
        "ReviewedAtUtc", "ReviewedByIssuer", "ReviewedBySubject",
        "VerifiedAtUtc", "VerifiedByIssuer", "VerifiedBySubject",
        "ReviewReasonCode", "TenantId", "CreatedAtUtc", "UpdatedAtUtc", "Version"
    )
    VALUES (
        gen_random_uuid(), v_staff_profile_id, {evidence_ref_sql},
        'ProfessionalRegistration', 'Synthetic CI Review Authority',
        'Verified', current_date - 30, current_date + 365,
        v_now, {issuer_sql}, {requester_sql},
        v_now, {issuer_sql}, {reviewer_sql},
        v_now, {issuer_sql}, {reviewer_sql},
        {reason_sql}, {tenant_sql}::uuid, v_now, v_now, gen_random_uuid()
    );

    INSERT INTO clinical_privileges (
        "Id", "StaffProfileId", "HospitalId", "DepartmentId",
        "CapabilityCode", "Status", "EffectiveFrom", "EffectiveUntil",
        "GrantedByIssuer", "GrantedBySubject",
        "ApprovedAtUtc", "ApprovedByIssuer", "ApprovedBySubject",
        "RevokedByIssuer", "RevokedBySubject", "RevokedAtUtc", "ReasonCode",
        "TenantId", "CreatedAtUtc", "UpdatedAtUtc", "Version"
    )
    SELECT
        gen_random_uuid(), v_staff_profile_id, {hospital_sql}::uuid,
        {department_sql}::uuid, capability, 'Active',
        current_date - 1, current_date + 365,
        {issuer_sql}, {requester_sql},
        v_now, {issuer_sql}, {reviewer_sql},
        NULL, NULL, NULL, {reason_sql},
        {tenant_sql}::uuid, v_now, v_now, gen_random_uuid()
    FROM (VALUES ('opd.encounter.sign'), ('opd.encounter.amend'), ('opd.prescription.sign'), ('opd.prescription.cancel'), ('ipd.admission.request')) AS capabilities(capability);
END
$heapcare_ci$;
"""
    command = [
        "docker", "compose",
        "--project-name", "heapcare-fullstack-ci",
        "--env-file", str(ENV_FILE),
        "-f", str(LOCAL_ROOT / "docker-compose.yml"),
        "-f", str(LOCAL_ROOT / "docker-compose.observability.yml"),
        "exec", "-T", "postgres",
        "psql", "-U", "compilecare", "-d", "compilecare",
        "-v", "ON_ERROR_STOP=1",
        "-c", sql,
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=30)
    if result.returncode != 0:
        safe_error = (result.stderr or result.stdout or "no database output")[-2000:]
        raise RuntimeError(f"Could not seed the synthetic verified clinician fixture: {safe_error}")

    # Return only the synthetic profile's opaque ID to the temporary browser
    # manifest. The browser needs it to verify providerStaffId filtering; the
    # ID is never printed into CI logs or copied to a persistent fixture.
    lookup_sql = (
        f'SELECT "Id"::text FROM staff_profiles '
        f'WHERE "TenantId" = {tenant_sql}::uuid AND "StaffCode" = {staff_code_sql};'
    )
    lookup_command = command[:-2] + ["-tA", "-c", lookup_sql]
    lookup = subprocess.run(
        lookup_command, capture_output=True, text=True, check=False, timeout=30
    )
    if lookup.returncode != 0:
        safe_error = (lookup.stderr or lookup.stdout or "no database output")[-2000:]
        raise RuntimeError(f"Could not resolve the synthetic clinician profile ID: {safe_error}")
    try:
        return str(uuid.UUID(lookup.stdout.strip()))
    except ValueError as error:
        raise RuntimeError("The synthetic clinician fixture did not return one valid staff profile ID.") from error


def seed_ci_system_role_fixture_for_acceptance(
    tenant_id: str,
    membership_id: str,
    role_code: str,
    scope_type: str = "Tenant",
    hospital_id: str | None = None,
    department_id: str | None = None,
) -> None:
    """Create a synthetic-only legacy role fixture in the disposable CI database.

    The production TenantAdmin API cannot create tenant-wide HospitalAdmin or
    ClinicalUser memberships. Older acceptance journeys still need an explicit
    legacy HospitalAdmin and isolated clinician identities, so convert only
    test-created FacilityViewer memberships inside this ephemeral database.
    This helper must never run against a shared or production database.
    """
    if role_code not in {"HospitalAdmin", "ClinicalUser"}:
        raise ValueError(f"Unsupported synthetic system-role fixture: {role_code!r}")
    if scope_type not in {"Tenant", "Hospital", "Department"}:
        raise ValueError(f"Unsupported synthetic scope type: {scope_type!r}")
    if scope_type == "Tenant" and (hospital_id or department_id):
        raise ValueError("Tenant scope cannot include hospital or department IDs.")
    if scope_type == "Hospital" and (not hospital_id or department_id):
        raise ValueError("Hospital scope requires only a hospital ID.")
    if scope_type == "Department" and (not hospital_id or not department_id):
        raise ValueError("Department scope requires both hospital and department IDs.")

    tenant_id = str(uuid.UUID(tenant_id))
    membership_id = str(uuid.UUID(membership_id))
    if hospital_id:
        hospital_id = str(uuid.UUID(hospital_id))
    if department_id:
        department_id = str(uuid.UUID(department_id))

    tenant_sql = _sql_literal(tenant_id)
    membership_sql = _sql_literal(membership_id)
    role_sql = _sql_literal(role_code)
    scope_sql = _sql_literal(scope_type)
    hospital_sql = f"{_sql_literal(hospital_id)}::uuid" if hospital_id else "NULL"
    department_sql = f"{_sql_literal(department_id)}::uuid" if department_id else "NULL"
    reason_sql = _sql_literal("Synthetic-only Local CI fixture; not a production role grant.")
    sql = f"""
DO $heapcare_ci$
DECLARE
    v_role_id uuid;
    v_assignment_id uuid;
    v_row_count integer;
    v_assignment_count integer;
BEGIN
    SELECT "Id"
      INTO v_role_id
      FROM tenant_roles
     WHERE "TenantId" = {tenant_sql}::uuid
       AND "Code" = {role_sql};

    IF v_role_id IS NULL THEN
        RAISE EXCEPTION 'Synthetic role % is missing from the isolated tenant', {role_sql};
    END IF;

    UPDATE tenant_memberships
       SET "Role" = {role_sql},
           "UpdatedAtUtc" = NOW(),
           "Version" = gen_random_uuid()
     WHERE "TenantId" = {tenant_sql}::uuid
       AND "Id" = {membership_sql}::uuid;
    GET DIAGNOSTICS v_row_count = ROW_COUNT;
    IF v_row_count <> 1 THEN
        RAISE EXCEPTION 'Expected exactly one synthetic membership update; got %', v_row_count;
    END IF;

    SELECT COUNT(*)
      INTO v_assignment_count
      FROM membership_role_assignments
     WHERE "TenantId" = {tenant_sql}::uuid
       AND "MembershipId" = {membership_sql}::uuid
       AND "Status" = 'Active';
    IF v_assignment_count <> 1 THEN
        RAISE EXCEPTION 'Expected exactly one active synthetic role assignment; got %', v_assignment_count;
    END IF;

    SELECT "Id"
      INTO v_assignment_id
      FROM membership_role_assignments
     WHERE "TenantId" = {tenant_sql}::uuid
       AND "MembershipId" = {membership_sql}::uuid
       AND "Status" = 'Active';

    UPDATE membership_role_assignments
       SET "RoleId" = v_role_id,
           "Reason" = {reason_sql},
           "UpdatedAtUtc" = NOW(),
           "Version" = gen_random_uuid()
     WHERE "TenantId" = {tenant_sql}::uuid
       AND "Id" = v_assignment_id;

    DELETE FROM tenant_membership_scopes
     WHERE "TenantId" = {tenant_sql}::uuid
       AND "MembershipId" = {membership_sql}::uuid;
    INSERT INTO tenant_membership_scopes (
        "Id", "TenantId", "MembershipId", "ScopeType", "HospitalId", "DepartmentId",
        "CreatedAtUtc", "UpdatedAtUtc", "Version"
    )
    VALUES (
        gen_random_uuid(), {tenant_sql}::uuid, {membership_sql}::uuid,
        {scope_sql}, {hospital_sql}, {department_sql}, NOW(), NOW(), gen_random_uuid()
    );

    DELETE FROM membership_role_assignment_scopes
     WHERE "TenantId" = {tenant_sql}::uuid
       AND "RoleAssignmentId" = v_assignment_id;
    INSERT INTO membership_role_assignment_scopes (
        "Id", "TenantId", "RoleAssignmentId", "ScopeType", "HospitalId", "DepartmentId",
        "CreatedAtUtc", "UpdatedAtUtc", "Version"
    )
    VALUES (
        gen_random_uuid(), {tenant_sql}::uuid, v_assignment_id,
        {scope_sql}, {hospital_sql}, {department_sql}, NOW(), NOW(), gen_random_uuid()
    );
END
$heapcare_ci$;
"""
    command = [
        "docker", "compose",
        "--project-name", "heapcare-fullstack-ci",
        "--env-file", str(ENV_FILE),
        "-f", str(LOCAL_ROOT / "docker-compose.yml"),
        "-f", str(LOCAL_ROOT / "docker-compose.observability.yml"),
        "exec", "-T", "postgres",
        "psql", "-U", "compilecare", "-d", "compilecare",
        "-v", "ON_ERROR_STOP=1",
        "-c", sql,
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=30)
    if result.returncode != 0:
        safe_error = (result.stderr or result.stdout or "no database output")[-2000:]
        raise RuntimeError(f"Could not create the synthetic-only {role_code} fixture: {safe_error}")


def run() -> None:
    if os.environ.get("HEAPCARE_CI_ACCEPTANCE") != "1":
        raise RuntimeError(
            "This script mutates Keycloak and PostgreSQL test data. "
            "Run it only from the isolated CI Compose workflow."
        )
    if not ENV_FILE.is_file():
        raise RuntimeError(f"Missing ephemeral environment file: {ENV_FILE}")

    env = read_env(ENV_FILE)
    admin_username = env.get("KEYCLOAK_ADMIN", "admin")
    admin_password = env.get("KEYCLOAK_ADMIN_PASSWORD", "")
    bootstrap_secret = env.get("PLATFORM_BOOTSTRAP_SECRET", "")
    if not admin_password or not bootstrap_secret:
        raise RuntimeError("The isolated CI environment is missing Keycloak or platform bootstrap credentials.")

    # Confirm discovery and issuer before creating any identity.
    discovery = require_status(
        "Read HeapCare OIDC discovery",
        request(KEYCLOAK, f"/realms/{REALM}/.well-known/openid-configuration"),
        200,
    )
    issuer = discovery["issuer"]
    if issuer != f"{KEYCLOAK}/realms/{REALM}":
        raise AssertionError(f"Unexpected OIDC issuer: {issuer!r}")

    admin_token = admin_access_token(admin_username, admin_password)
    admin = KeycloakAdmin(KEYCLOAK, admin_token)
    client_uuid = create_ci_client(admin)

    suffix = secrets.token_hex(4)
    password = secrets.token_urlsafe(24)
    usernames = {
        name: f"heapcare-ci-{name}-{suffix}"
        for name in ("platform", "tenant-a-admin", "tenant-b-admin", "shared", "facility-viewer", "facility-manager", "patient-registrar", "clinical-user", "clinical-unverified", "custom-role-user", "delegated-admin", "identity-lifecycle", "invitation-user", "invitation-lifecycle", "ipd-coordinator", "clinician-requester", "clinician-reviewer", "tenant-admin-hospital-admin", "tenant-admin-negative-broad-hospital-admin", "tenant-admin-negative-clinical-user", "tenant-admin-negative-tenant-admin", "site-hospital-admin", "invitation-acceptance-e2e", "asset-inventory-manager", "asset-service-reader", "vendor-manager")
    }
    subjects: dict[str, str] = {}
    tokens: dict[str, str] = {}
    for name, username in usernames.items():
        create_user(admin, username, password)
        tokens[name], subjects[name] = user_access_token(username, password, issuer)

    api = Api(API)

    # Bootstrap a persisted platform operator through the Development-only
    # endpoint, using a token actually issued and signed by local Keycloak.
    require_status(
        "Bootstrap platform operator using real Keycloak identity",
        api.call(
            "POST",
            "/api/v1/platform/bootstrap/operator",
            tokens["platform"],
            payload={"bootstrapSecret": bootstrap_secret},
        ),
        201,
    )
    operator_status = require_status(
        "Read persisted platform operator status",
        api.call("GET", "/api/v1/platform/operator/status", tokens["platform"]),
        200,
    )
    if operator_status.get("isPlatformOperator") is not True:
        raise AssertionError("The real Keycloak identity was not persisted as a platform operator.")

    # Provider-wide identity lifecycle is PlatformOperator-only and remains
    # independent from TenantMembership state.
    provider_capabilities = require_status(
        "Read local Keycloak identity provider capabilities",
        api.call("GET", "/api/v1/platform/identity-provider/capabilities", tokens["platform"]),
        200,
    )
    if (
        provider_capabilities.get("provider") != "Keycloak"
        or provider_capabilities.get("isConfigured") is not True
        or provider_capabilities.get("canReadIdentityStatus") is not True
        or provider_capabilities.get("canEnableDisableIdentity") is not True
        or provider_capabilities.get("canRevokeSessions") is not True
        or provider_capabilities.get("canInitiatePasswordRecovery") is not False
        or provider_capabilities.get("canSendInvitations") is not False
    ):
        raise AssertionError(f"Unexpected local Keycloak provider capabilities: {provider_capabilities!r}")

    provider_identity = {"issuer": issuer, "subject": subjects["identity-lifecycle"]}
    provider_status_before = require_status(
        "Read provider identity status",
        api.call(
            "POST",
            "/api/v1/platform/identity-provider/identities/status",
            tokens["platform"],
            payload=provider_identity,
        ),
        200,
    )
    if provider_status_before.get("outcome") != "Succeeded" or provider_status_before.get("value", {}).get("isEnabled") is not True:
        raise AssertionError(f"New Keycloak identity should be enabled: {provider_status_before!r}")

    provider_disabled = require_status(
        "Disable a provider identity without changing tenant memberships",
        api.call(
            "POST",
            "/api/v1/platform/identity-provider/identities/disable",
            tokens["platform"],
            payload=provider_identity,
        ),
        200,
    )
    if provider_disabled.get("outcome") != "Succeeded":
        raise AssertionError(f"Keycloak provider disable was not confirmed: {provider_disabled!r}")
    provider_status_disabled = require_status(
        "Verify Keycloak provider identity is disabled",
        api.call(
            "POST",
            "/api/v1/platform/identity-provider/identities/status",
            tokens["platform"],
            payload=provider_identity,
        ),
        200,
    )
    if provider_status_disabled.get("value", {}).get("isEnabled") is not False:
        raise AssertionError(f"Keycloak provider identity remained enabled: {provider_status_disabled!r}")

    provider_enabled = require_status(
        "Re-enable a provider identity",
        api.call(
            "POST",
            "/api/v1/platform/identity-provider/identities/enable",
            tokens["platform"],
            payload=provider_identity,
        ),
        200,
    )
    if provider_enabled.get("outcome") != "Succeeded":
        raise AssertionError(f"Keycloak provider enable was not confirmed: {provider_enabled!r}")

    provider_session_revocation = require_status(
        "Revoke Keycloak provider sessions",
        api.call(
            "POST",
            "/api/v1/platform/identity-provider/identities/revoke-sessions",
            tokens["platform"],
            payload=provider_identity,
        ),
        200,
    )
    if (
        provider_session_revocation.get("outcome") != "Succeeded"
        or "may remain valid until expiry" not in provider_session_revocation.get("value", {}).get("description", "")
    ):
        raise AssertionError(f"Keycloak session revocation result was not accurately reported: {provider_session_revocation!r}")

    recovery_status, recovery_body, _ = api.call(
        "POST",
        "/api/v1/platform/identity-provider/identities/password-recovery",
        tokens["platform"],
        payload=provider_identity,
    )
    if recovery_status != 501 or recovery_body.get("outcome") != "Unsupported":
        raise AssertionError(
            f"Password recovery without local SMTP must be explicitly unsupported: {(recovery_status, recovery_body)!r}"
        )

    expect_api_status(
        "Tenant administrator cannot operate on a provider identity across tenants",
        api,
        "GET",
        "/api/v1/platform/identity-provider/capabilities",
        tokens["tenant-a-admin"],
        None,
        403,
    )

    print(
        "Verified PlatformOperator-only Keycloak status, disable/enable, session logout, "
        "explicit unsupported password recovery and separation from tenant membership lifecycle."
    )

    tenant_a = create_tenant(api, tokens["platform"], "CI Tenant A", f"ci-a-{suffix}")
    tenant_b = create_tenant(api, tokens["platform"], "CI Tenant B", f"ci-b-{suffix}")

    tenant_a_admin_membership_id = provision_initial_admin(
        api, tokens["platform"], tenant_a, issuer, subjects["tenant-a-admin"]
    )
    provision_initial_admin(api, tokens["platform"], tenant_b, issuer, subjects["tenant-b-admin"])
    set_tenant_active(api, tokens["platform"], tenant_a)
    set_tenant_active(api, tokens["platform"], tenant_b)

    tenant_admin_contexts = require_status(
        "Read the initial TenantAdmin's persisted tenant context",
        api.call("GET", "/api/v1/me/tenant-contexts?page=1&pageSize=50", tokens["tenant-a-admin"]),
        200,
    )
    tenant_admin_context = next(
        (item for item in tenant_admin_contexts.get("items", []) if item.get("tenantId") == tenant_a),
        None,
    )
    expected_tenant_admin_permissions = {
        "facility.read",
        "facility.write",
        "membership.manage",
        "membership.role.assign.nonclinical-system",
    }
    if (
        tenant_admin_context is None
        or tenant_admin_context.get("role") != "TenantAdmin"
        or set(tenant_admin_context.get("permissions", [])) != expected_tenant_admin_permissions
    ):
        raise AssertionError(
            "The initial TenantAdmin must receive only the approved non-clinical tenant-wide grants: "
            f"{tenant_admin_context!r}"
        )

    # Provider account state must not silently rewrite an existing tenant
    # membership or its independently scoped role assignments.
    lifecycle_membership_id = create_membership(
        api, tokens["tenant-a-admin"], tenant_a, issuer, subjects["identity-lifecycle"], "FacilityViewer"
    )
    provider_disabled_with_membership = require_status(
        "Disable provider identity after tenant membership exists",
        api.call(
            "POST",
            "/api/v1/platform/identity-provider/identities/disable",
            tokens["platform"],
            payload={"issuer": issuer, "subject": subjects["identity-lifecycle"]},
        ),
        200,
    )
    if provider_disabled_with_membership.get("outcome") != "Succeeded":
        raise AssertionError(
            f"Provider disable was not confirmed for an existing tenant member: {provider_disabled_with_membership!r}"
        )
    memberships_after_provider_disable = require_status(
        "Verify provider disable preserves tenant membership",
        api.call(
            "GET",
            "/api/v1/tenant/memberships?page=1&pageSize=100",
            tokens["tenant-a-admin"],
            tenant_a,
        ),
        200,
    )
    preserved_memberships = [
        value for value in memberships_after_provider_disable.get("items", [])
        if value.get("id") == lifecycle_membership_id
    ]
    if (
        len(preserved_memberships) != 1
        or preserved_memberships[0].get("issuer") != issuer
        or preserved_memberships[0].get("subject") != subjects["identity-lifecycle"]
        or preserved_memberships[0].get("isActive") is not True
    ):
        raise AssertionError(
            "Disabling a Keycloak identity must not deactivate or delete its tenant membership: "
            f"{preserved_memberships!r}"
        )
    preserved_assignments = require_status(
        "Verify provider disable preserves assigned tenant roles",
        api.call(
            "GET",
            f"/api/v1/tenant/memberships/{lifecycle_membership_id}/role-assignments",
            tokens["tenant-a-admin"],
            tenant_a,
        ),
        200,
    )
    if (
        len(preserved_assignments) != 1
        or preserved_assignments[0].get("roleCode") != "FacilityViewer"
        or preserved_assignments[0].get("status") != "Active"
    ):
        raise AssertionError(
            "Disabling a Keycloak identity must not revoke its independently assigned tenant role: "
            f"{preserved_assignments!r}"
        )
    provider_enabled_with_membership = require_status(
        "Re-enable provider identity without recreating tenant access",
        api.call(
            "POST",
            "/api/v1/platform/identity-provider/identities/enable",
            tokens["platform"],
            payload={"issuer": issuer, "subject": subjects["identity-lifecycle"]},
        ),
        200,
    )
    if provider_enabled_with_membership.get("outcome") != "Succeeded":
        raise AssertionError(
            f"Provider enable was not confirmed for an existing tenant member: {provider_enabled_with_membership!r}"
        )
    reauthenticated_token, reauthenticated_subject = user_access_token(
        usernames["identity-lifecycle"], password, issuer
    )
    if reauthenticated_subject != subjects["identity-lifecycle"]:
        raise AssertionError("Re-enabled provider identity resolved to a different OIDC subject.")
    restored_contexts = require_status(
        "Verify re-enabled identity retains its tenant context",
        api.call(
            "GET",
            "/api/v1/me/tenant-contexts?page=1&pageSize=50",
            reauthenticated_token,
        ),
        200,
    )
    restored_items = [
        value for value in restored_contexts.get("items", [])
        if value.get("tenantId") == tenant_a
    ]
    if len(restored_items) != 1 or restored_items[0].get("role") != "FacilityViewer":
        raise AssertionError(
            "Re-enabling the provider identity must restore authentication to the existing membership, not recreate it: "
            f"{restored_contexts!r}"
        )

    # One validated Keycloak principal can hold a separate global platform
    # operator record and an explicitly provisioned tenant membership.
    # Platform status itself must not create tenant access.
    create_membership(
        api, tokens["tenant-a-admin"], tenant_a, issuer, subjects["platform"], "FacilityViewer"
    )
    platform_contexts = require_status(
        "Read PlatformOperator identity's explicit tenant membership",
        api.call("GET", "/api/v1/me/tenant-contexts?page=1&pageSize=50", tokens["platform"]),
        200,
    )
    platform_items = platform_contexts.get("items", [])
    if platform_contexts.get("totalCount") != 1 or len(platform_items) != 1:
        raise AssertionError(
            f"PlatformOperator identity should have exactly its explicit Tenant A membership: {platform_contexts!r}"
        )
    platform_context = platform_items[0]
    if (
        platform_context.get("tenantId") != tenant_a
        or platform_context.get("role") != "FacilityViewer"
        or set(platform_context.get("permissions", [])) != {"facility.read"}
    ):
        raise AssertionError(f"Unexpected PlatformOperator tenant membership: {platform_context!r}")
    if set(platform_context.get("permissions", [])).intersection(
        {"patient.read", "patient.identity.read", "patient.register", "encounter.read", "encounter.manage", "inpatient.read", "inpatient.admit"}
    ):
        raise AssertionError("PlatformOperator FacilityViewer membership gained patient, clinical or IPD permissions.")
    operator_status_after_membership = require_status(
        "PlatformOperator status remains independent of tenant membership",
        api.call("GET", "/api/v1/platform/operator/status", tokens["platform"]),
        200,
    )
    if operator_status_after_membership.get("isPlatformOperator") is not True:
        raise AssertionError("Tenant membership changed the independent PlatformOperator registry status.")
    expect_api_status(
        "PlatformOperator identity can use its explicit FacilityViewer membership in Tenant A",
        api, "GET", "/api/v1/hospitals", tokens["platform"], tenant_a, 200
    )
    expect_api_status(
        "PlatformOperator identity without Tenant B membership cannot select Tenant B",
        api, "GET", "/api/v1/hospitals", tokens["platform"], tenant_b, 403
    )
    expect_api_status(
        "PlatformOperator FacilityViewer membership cannot register patients",
        api, "POST", "/api/v1/hospitals/00000000-0000-0000-0000-000000000000/patients",
        tokens["platform"], tenant_a, 403,
        {"givenName": "CI", "middleName": None, "familyName": "PlatformIdentity", "dateOfBirth": "1990-01-02"}
    )

    print(
        "Verified one real Keycloak identity is both a PlatformOperator and an explicit "
        "FacilityViewer tenant member, without Tenant B, patient, clinical or IPD privilege expansion."
    )

    # The same external user has different persisted roles in two tenants.
    membership_a = create_membership(
        api, tokens["tenant-a-admin"], tenant_a, issuer, subjects["shared"], "FacilityViewer"
    )
    seed_ci_system_role_fixture_for_acceptance(tenant_a, membership_a, "HospitalAdmin", "Tenant")
    membership_b = create_membership(
        api, tokens["tenant-b-admin"], tenant_b, issuer, subjects["shared"], "FacilityViewer"
    )

    # Provision one real Keycloak identity for each remaining persisted tenant
    # role. These memberships are isolated to the synthetic CI tenant and are
    # used to verify the API's server-derived permission contexts end to end.
    role_memberships = {
        "FacilityViewer": create_membership(
            api, tokens["tenant-a-admin"], tenant_a, issuer, subjects["facility-viewer"], "FacilityViewer"
        ),
        "FacilityManager": create_membership(
            api, tokens["tenant-a-admin"], tenant_a, issuer, subjects["facility-manager"], "FacilityManager"
        ),
        "PatientRegistrar": create_membership(
            api, tokens["tenant-a-admin"], tenant_a, issuer, subjects["patient-registrar"], "PatientRegistrar"
        ),
        "ClinicalUser": create_membership(
            api, tokens["tenant-a-admin"], tenant_a, issuer, subjects["clinical-user"], "FacilityViewer"
        ),
        "ClinicalUserUnverified": create_membership(
            api, tokens["tenant-a-admin"], tenant_a, issuer, subjects["clinical-unverified"], "FacilityViewer"
        ),
    }

    # Exercise persisted custom-role administration using real Keycloak identities
    # and the isolated CI tenant. These are synthetic-only API acceptance checks.
    roles_path = "/api/v1/tenant/roles"
    tenant_admin_assignable_permissions = require_status(
        "List permissions delegable by TenantAdmin",
        api.call("GET", f"{roles_path}/permissions", tokens["tenant-a-admin"], tenant_a),
        200,
    )
    tenant_admin_assignable_codes = {
        item.get("code") for item in tenant_admin_assignable_permissions if isinstance(item, dict)
    }
    tenant_admin_forbidden_grants = {
        "facility.delete",
        "asset.read",
        "asset.manage",
        "asset.service.read",
        "asset.service.record",
        "patient.read",
        "patient.register",
        "patient.identity.read",
        "billing.invoice.read",
        "billing.invoice.manage",
        "billing.payment.manage",
        "billing.patient.identity.read",
        "staff.read",
        "staff.manage",
        "appointment.read",
        "appointment.manage",
        "queue.read",
        "queue.manage",
        "encounter.read",
        "encounter.manage",
        "encounter.sign",
        "encounter.amend",
        "medication.catalogue.read",
        "medication.catalogue.manage",
        "prescription.read",
        "prescription.manage",
        "prescription.sign",
        "prescription.cancel",
        "inpatient.admission.request",
        "inpatient.admission.approve",
        "inpatient.read",
        "inpatient.admit",
        "inpatient.bed.assign",
        "inpatient.bed.transfer",
    }
    unexpected_tenant_admin_grants = tenant_admin_assignable_codes & tenant_admin_forbidden_grants
    if unexpected_tenant_admin_grants:
        raise AssertionError(
            "TenantAdmin's assignable permission catalogue exposed protected patient, billing, staff, "
            f"clinical or IPD grants: {sorted(unexpected_tenant_admin_grants)!r}"
        )

    hospital_admin_assignable_permissions = require_status(
        "List permissions delegable by the isolated legacy HospitalAdmin",
        api.call("GET", f"{roles_path}/permissions", tokens["shared"], tenant_a),
        200,
    )
    assignable_codes = {
        item.get("code") for item in hospital_admin_assignable_permissions if isinstance(item, dict)
    }

    # Billing patient identity is deliberately non-delegable through the
    # tenant role-administration API. This Local workflow proves the denial
    # using real Keycloak actors; a separate SQL fixture below inserts the
    # exact permission pair only into this isolated ephemeral CI database.
    billing_identity_permissions = {
        "billing.invoice.read",
        "billing.patient.identity.read",
    }
    hospital_admin_billing_role_attempt = api.call(
        "POST",
        roles_path,
        tokens["shared"],
        tenant_a,
        {
            "name": "CI HospitalAdmin Billing Identity Must Be Denied",
            "description": "Baseline HospitalAdmin cannot delegate the critical billing identity capability.",
            "permissionCodes": sorted(billing_identity_permissions),
            "reason": "Verify billing patient identity remains outside the custom-role grant path."
        },
    )
    require_status(
        "Baseline HospitalAdmin cannot create a custom role containing billing patient identity",
        hospital_admin_billing_role_attempt,
        403,
    )

    facility_viewer_billing_role_attempt = api.call(
        "POST",
        roles_path,
        tokens["facility-viewer"],
        tenant_a,
        {
            "name": "CI FacilityViewer Billing Identity Must Be Denied",
            "description": "A baseline FacilityViewer cannot provision patient identity for Billing.",
            "permissionCodes": sorted(billing_identity_permissions),
            "reason": "Verify the critical billing identity capability is not tenant-delegable."
        },
    )
    require_status(
        "FacilityViewer cannot create a custom role containing billing patient identity",
        facility_viewer_billing_role_attempt,
        403,
    )

    protected_and_gated = {
        "membership.role.assign.system",
        "billing.patient.identity.read",
        "inpatient.read",
        "inpatient.admit",
        "inpatient.bed.assign",
        "inpatient.bed.transfer",
        "inpatient.admission.cancel",
        "inpatient.admission.discharge",
    }
    if assignable_codes.intersection(protected_and_gated):
        raise AssertionError(
            "The assignable permission catalogue exposed a protected, clinical, or hospital-gated permission."
        )

    clinician_governance_permission_codes = {
        "clinician.identity.read",
        "clinician.identity.link.request",
        "clinician.identity.link.approve",
        "clinician.credential.read",
        "clinician.credential.manage",
        "clinician.privilege.read",
        "clinician.privilege.manage",
    }
    if not clinician_governance_permission_codes.issubset(assignable_codes):
        raise AssertionError(
            "The clinician governance permission catalogue is missing explicit custom-role grants: "
            f"{sorted(clinician_governance_permission_codes - assignable_codes)!r}"
        )

    if "appointment.read" not in assignable_codes:
        raise AssertionError("The appointment-read permission must remain explicitly assignable to custom roles.")

    baseline_roles = require_status(
        "List persisted tenant roles",
        api.call("GET", roles_path, tokens["tenant-a-admin"], tenant_a),
        200,
    )
    baseline_codes = {item.get("code") for item in baseline_roles if isinstance(item, dict)}
    expected_system_roles = {
        "HospitalAdmin",
        "FacilityManager",
        "FacilityViewer",
        "PatientRegistrar",
    }
    if not expected_system_roles.issubset(baseline_codes):
        raise AssertionError(
            f"The persisted tenant role catalogue is missing system roles: {expected_system_roles - baseline_codes!r}"
        )
    if {"ClinicalUser", "TenantAdmin"} & baseline_codes:
        raise AssertionError("TenantAdmin must not be offered ClinicalUser or TenantAdmin for delegation.")

    for baseline_role in baseline_roles:
        if baseline_role.get("isSystem") is not True:
            continue
        baseline_grants = set(baseline_role.get("permissionCodes", []))
        unexpected = baseline_grants.intersection({
            "medication.catalogue.read",
            "medication.catalogue.manage",
            "prescription.read",
            "prescription.manage",
            "prescription.sign",
            "prescription.cancel",
            "billing.patient.identity.read",
            "asset.read",
            "asset.manage",
            "asset.service.read",
            "asset.service.record",
            "inpatient.admission.request",
            "inpatient.admission.approve",
            *clinician_governance_permission_codes,
        })
        if unexpected:
            raise AssertionError(
                f"Baseline system role {baseline_role.get('code')!r} unexpectedly includes prescription grants: {sorted(unexpected)!r}"
            )



    custom_role = require_status(
        "Create least-privilege custom facility-read role",
        api.call(
            "POST",
            roles_path,
            tokens["tenant-a-admin"],
            tenant_a,
            {
                "name": "CI Facility Read Custom",
                "description": "Real Keycloak custom role acceptance",
                "permissionCodes": ["facility.read"],
                "reason": "Verify persisted custom-role creation",
            },
        ),
        201,
    )
    custom_role_id = custom_role.get("id")
    custom_role_code = custom_role.get("code")
    if (
        not custom_role_id
        or not custom_role_code
        or custom_role.get("isSystem") is not False
        or custom_role.get("isActive") is not True
        or set(custom_role.get("permissionCodes", [])) != {"facility.read"}
    ):
        raise AssertionError(f"Custom role creation returned an unexpected representation: {custom_role!r}")

    custom_membership_id = create_membership(
        api,
        tokens["tenant-a-admin"],
        tenant_a,
        issuer,
        subjects["custom-role-user"],
        custom_role_code,
    )
    custom_contexts = require_status(
        "Read the custom-role user's persisted tenant context",
        api.call(
            "GET",
            "/api/v1/me/tenant-contexts?page=1&pageSize=50",
            tokens["custom-role-user"],
        ),
        200,
    )
    custom_items = custom_contexts.get("items", [])
    if len(custom_items) != 1:
        raise AssertionError(f"Expected one custom-role tenant membership: {custom_contexts!r}")
    custom_context = custom_items[0]
    if (
        custom_context.get("role") != custom_role_code
        or set(custom_context.get("permissions", [])) != {"facility.read"}
    ):
        raise AssertionError(
            f"The API did not derive the custom role's exact persisted permissions: {custom_context!r}"
        )
    expect_api_status(
        "Custom FacilityReader can read facilities",
        api,
        "GET",
        "/api/v1/hospitals",
        tokens["custom-role-user"],
        tenant_a,
        200,
    )
    expect_api_status(
        "Custom FacilityReader cannot create facilities",
        api,
        "POST",
        "/api/v1/hospitals",
        tokens["custom-role-user"],
        tenant_a,
        403,
        {"name": "Forbidden Custom Facility", "code": f"FORBIDDEN-{suffix.upper()}"},
    )

    updated_role = require_status(
        "Change custom role grants from facility.read to patient.identity.read",
        api.call(
            "PUT",
            f"{roles_path}/{custom_role_id}",
            tokens["shared"],
            tenant_a,
            {
                "name": "CI Identity Reader Custom",
                "description": "Updated real Keycloak custom role acceptance",
                "permissionCodes": ["patient.identity.read"],
                "reason": "Verify persisted permission changes",
            },
        ),
        200,
    )
    if set(updated_role.get("permissionCodes", [])) != {"patient.identity.read"}:
        raise AssertionError(f"Custom role update did not persist the requested grants: {updated_role!r}")
    updated_contexts = require_status(
        "Verify custom permission changes take effect on the next request",
        api.call(
            "GET",
            "/api/v1/me/tenant-contexts?page=1&pageSize=50",
            tokens["custom-role-user"],
        ),
        200,
    )
    updated_context = updated_contexts.get("items", [None])[0]
    if (
        updated_context is None
        or updated_context.get("role") != custom_role_code
        or set(updated_context.get("permissions", [])) != {"patient.identity.read"}
    ):
        raise AssertionError(
            f"The next-request permission resolver returned stale custom-role grants: {updated_contexts!r}"
        )
    expect_api_status(
        "Updated custom role no longer grants facility reads",
        api,
        "GET",
        "/api/v1/hospitals",
        tokens["custom-role-user"],
        tenant_a,
        403,
    )

    require_status(
        "Deactivate custom-role membership before role lifecycle test",
        api.call(
            "POST",
            f"/api/v1/tenant/memberships/{custom_membership_id}/deactivate",
            tokens["tenant-a-admin"],
            tenant_a,
        ),
        200,
    )
    require_status(
        "Deactivate unassigned custom role",
        api.call(
            "POST",
            f"{roles_path}/{custom_role_id}/deactivate",
            tokens["tenant-a-admin"],
            tenant_a,
            {"reason": "Verify custom-role deactivation"},
        ),
        200,
    )
    expect_api_status(
        "An inactive custom role cannot reactivate its membership",
        api,
        "POST",
        f"/api/v1/tenant/memberships/{custom_membership_id}/reactivate",
        tokens["tenant-a-admin"],
        tenant_a,
        400,
    )
    require_status(
        "Reactivate the custom role before its membership",
        api.call(
            "POST",
            f"{roles_path}/{custom_role_id}/reactivate",
            tokens["tenant-a-admin"],
            tenant_a,
            {"reason": "Restore custom role for membership test"},
        ),
        200,
    )
    expect_api_status(
        "TenantAdmin cannot reactivate membership after a custom role gains patient identity access",
        api,
        "POST",
        f"/api/v1/tenant/memberships/{custom_membership_id}/reactivate",
        tokens["tenant-a-admin"],
        tenant_a,
        403,
    )
    require_status(
        "HospitalAdmin reactivates membership after role restoration within its delegated authority",
        api.call(
            "POST",
            f"/api/v1/tenant/memberships/{custom_membership_id}/reactivate",
            tokens["shared"],
            tenant_a,
        ),
        200,
    )

    # A custom membership administrator may manage roles, but may only delegate
    # permissions that are present in their own current persisted grant set.
    delegator_role = require_status(
        "Create a restricted delegated-role administrator",
        api.call(
            "POST",
            roles_path,
            tokens["tenant-a-admin"],
            tenant_a,
            {
                "name": "CI Delegated Role Admin",
                "description": "Restricted role administration acceptance",
                "permissionCodes": ["membership.manage", "facility.read"],
                "reason": "Verify delegated administrator boundaries",
            },
        ),
        201,
    )
    delegator_membership_id = create_membership(
        api,
        tokens["tenant-a-admin"],
        tenant_a,
        issuer,
        subjects["delegated-admin"],
        delegator_role["code"],
    )
    excessive_delegation = api.call(
        "POST",
        roles_path,
        tokens["delegated-admin"],
        tenant_a,
        {
            "name": "CI Excessive Permission Role",
            "description": "Must not be creatable by a restricted delegator",
            "permissionCodes": ["facility.delete"],
            "reason": "Verify delegation subset enforcement",
        },
    )
    require_status(
        "Custom membership administrator cannot delegate permissions they do not hold",
        (excessive_delegation[0], excessive_delegation[1], excessive_delegation[2]),
        403,
    )
    gated_delegation = api.call(
        "POST",
        roles_path,
        tokens["delegated-admin"],
        tenant_a,
        {
            "name": "CI Gated IPD Role",
            "description": "Must not expose gated IPD capabilities",
            "permissionCodes": ["inpatient.admit"],
            "reason": "Verify IPD permissions remain non-assignable",
        },
    )
    require_status(
        "Custom administrator cannot delegate non-assignable IPD permissions",
        (gated_delegation[0], gated_delegation[1], gated_delegation[2]),
        403,
    )

    hospital_a = create_hospital(
        api, tokens["shared"], tenant_a, "CI Hospital A", f"A-{suffix.upper()}"
    )
    hospital_b = create_hospital(
        api, tokens["tenant-b-admin"], tenant_b, "CI Hospital B", f"B-{suffix.upper()}"
    )

    assert_hospital_operating_facility_mapping(tenant_a, hospital_a)
    assert_hospital_operating_facility_mapping(tenant_b, hospital_b)
    print("Verified Hospital A and B each own one tenant-scoped Hospital CareFacility and one primary physical Hospital site.")

    asset_permission_codes = {"asset.read", "asset.manage", "asset.service.read", "asset.service.record"}
    if not asset_permission_codes.issubset(assignable_codes):
        raise AssertionError(
            "Tenant-wide HospitalAdmin cannot delegate the explicitly governed asset inventory permissions: "
            f"{sorted(asset_permission_codes - assignable_codes)!r}"
        )

    asset_role = require_status(
        "Create HospitalAdmin-delegated asset inventory role",
        api.call(
            "POST",
            roles_path,
            tokens["shared"],
            tenant_a,
            {
                "name": "CI Hospital Asset Inventory Manager",
                "description": "Synthetic custom role for one hospital's equipment inventory.",
                "permissionCodes": sorted(asset_permission_codes),
                "reason": "Verify HospitalAdmin can delegate asset access without inheriting it.",
            },
        ),
        201,
    )
    asset_role_code = asset_role.get("code")
    if (
        not asset_role_code
        or asset_role.get("isSystem") is not False
        or set(asset_role.get("permissionCodes", [])) != asset_permission_codes
    ):
        raise AssertionError(f"Unexpected HospitalAdmin asset custom role: {asset_role!r}")

    asset_membership_id = create_membership(
        api,
        tokens["shared"],
        tenant_a,
        issuer,
        subjects["asset-inventory-manager"],
        "FacilityViewer",
    )
    asset_assignment = require_status(
        "Assign asset inventory role to one hospital",
        api.call(
            "POST",
            f"/api/v1/tenant/memberships/{asset_membership_id}/role-assignments",
            tokens["shared"],
            tenant_a,
            {
                "roleCode": asset_role_code,
                "scopes": [{"scopeType": "Hospital", "hospitalId": hospital_a}],
                "effectiveFromUtc": None,
                "effectiveUntilUtc": None,
                "reason": "Limit asset inventory access to Hospital A.",
            },
        ),
        201,
    )
    if (
        asset_assignment.get("roleCode") != asset_role_code
        or asset_assignment.get("status") != "Active"
        or asset_assignment.get("scopes") != [
            {"scopeType": "Hospital", "hospitalId": hospital_a, "departmentId": None}
        ]
    ):
        raise AssertionError(f"Asset assignment did not retain Hospital A-only scope: {asset_assignment!r}")

    asset_route = f"/api/v1/hospitals/{hospital_a}/assets"
    asset_created = require_status(
        "Register synthetic asset with real Keycloak-issued custom-role identity",
        api.call(
            "POST",
            asset_route,
            tokens["asset-inventory-manager"],
            tenant_a,
            {
                "assetTag": f"CI-ASSET-{suffix.upper()}",
                "name": "Synthetic diagnostic imaging asset",
                "category": "Imaging",
                "manufacturer": "Synthetic Vendor",
                "model": "SIM-100",
                "serialNumber": f"SYNTH-{suffix.upper()}",
                "acquiredOn": "2026-01-01",
                "location": "Radiology",
                "isActive": True,
            },
        ),
        201,
    )
    asset_id = asset_created.get("id")
    if not asset_id or asset_created.get("hospitalId") != hospital_a:
        raise AssertionError(f"Asset creation escaped its selected hospital: {asset_created!r}")

    asset_search = require_status(
        "Search selected hospital asset inventory",
        api.call(
            "GET",
            asset_route + f"?query={urllib.parse.quote(asset_created['assetTag'])}&page=1&pageSize=10",
            tokens["asset-inventory-manager"],
            tenant_a,
        ),
        200,
    )
    if (
        asset_search.get("totalCount") != 1
        or len(asset_search.get("items", [])) != 1
        or asset_search["items"][0].get("id") != asset_id
    ):
        raise AssertionError(f"Asset search returned unexpected records: {asset_search!r}")

    asset_updated = require_status(
        "Update selected hospital asset inventory record",
        api.call(
            "PUT",
            asset_route + f"/{asset_id}",
            tokens["asset-inventory-manager"],
            tenant_a,
            {
                "assetTag": asset_created["assetTag"],
                "name": "Synthetic diagnostic imaging asset - updated",
                "category": "Imaging",
                "manufacturer": "Synthetic Vendor",
                "model": "SIM-100",
                "serialNumber": f"SYNTH-{suffix.upper()}",
                "acquiredOn": "2026-01-01",
                "location": "Radiology / Room 2",
                "isActive": False,
            },
        ),
        200,
    )
    if asset_updated.get("isActive") is not False:
        raise AssertionError("Asset update did not persist its inactive state.")

    asset_service_route = asset_route + f"/{asset_id}/service-records"
    invalid_service_record = api.call(
        "POST",
        asset_service_route,
        tokens["asset-inventory-manager"],
        tenant_a,
        {
            "activityType": "Preventive maintenance",
            "referenceNumber": f"CI-WO-INVALID-{suffix}",
            "providerName": "Synthetic Service Partner",
            "performedOn": "2026-06-01",
            "nextDueOn": "2026-05-31",
            "summary": "Synthetic service record with an invalid next-due date.",
            "notes": None,
        },
    )
    require_status("Asset service record rejects a next-due date before the performed date", invalid_service_record, 400)

    asset_service_record = require_status(
        "Append hospital-scoped asset service history with a real Keycloak identity",
        api.call(
            "POST",
            asset_service_route,
            tokens["asset-inventory-manager"],
            tenant_a,
            {
                "activityType": "Preventive maintenance",
                "referenceNumber": f"CI-WO-{suffix}",
                "providerName": "Synthetic Service Partner",
                "performedOn": "2026-06-01",
                "nextDueOn": "2027-06-01",
                "summary": "Synthetic maintenance activity recorded for integration validation.",
                "notes": "Inventory-only entry; not a calibration certificate or device-use authorization.",
            },
        ),
        201,
    )
    if (
        not asset_service_record.get("id")
        or asset_service_record.get("assetId") != asset_id
        or asset_service_record.get("hospitalId") != hospital_a
        or asset_service_record.get("activityType") != "Preventive maintenance"
    ):
        raise AssertionError(f"Asset service history was not linked to the correct hospital asset: {asset_service_record!r}")

    asset_service_history = require_status(
        "List service history for the selected hospital asset",
        api.call(
            "GET",
            asset_service_route + "?page=1&pageSize=10",
            tokens["asset-inventory-manager"],
            tenant_a,
        ),
        200,
    )
    if (
        asset_service_history.get("totalCount") != 1
        or len(asset_service_history.get("items", [])) != 1
        or asset_service_history["items"][0].get("id") != asset_service_record["id"]
    ):
        raise AssertionError(f"Asset service-history list returned unexpected records: {asset_service_history!r}")

    asset_service_due_route = asset_route + "/service-due?page=1&pageSize=10"
    asset_service_due = require_status(
        "Read the hospital-scoped service follow-up worklist with a real Keycloak identity",
        api.call(
            "GET",
            asset_service_due_route,
            tokens["asset-inventory-manager"],
            tenant_a,
        ),
        200,
    )
    due_items = asset_service_due.get("items", [])
    if (
        asset_service_due.get("totalCount") != 1
        or len(due_items) != 1
        or due_items[0].get("assetId") != asset_id
        or due_items[0].get("serviceRecordId") != asset_service_record.get("id")
        or due_items[0].get("nextDueOn") != "2027-06-01"
        or due_items[0].get("isActive") is not False
    ):
        raise AssertionError(
            "Real-Keycloak service-due worklist did not return the latest operator-entered due date "
            f"with the persisted inactive asset state: {asset_service_due!r}"
        )

    # A service-only operator can read follow-up history without receiving
    # asset-register access or permission to append service activity.
    service_reader_membership_id = create_membership(
        api,
        tokens["shared"],
        tenant_a,
        issuer,
        subjects["asset-service-reader"],
        "FacilityViewer",
    )
    service_reader_role = require_status(
        "Create HospitalAdmin-delegated service-read-only role",
        api.call(
            "POST",
            roles_path,
            tokens["shared"],
            tenant_a,
            {
                "name": "CI Asset Service Reader",
                "description": "Synthetic role for read-only asset service follow-up.",
                "permissionCodes": ["asset.service.read"],
                "reason": "Verify service follow-up can be read without asset register or record-write access.",
            },
        ),
        201,
    )
    service_reader_assignment = require_status(
        "Assign service-read-only role to Hospital A",
        api.call(
            "POST",
            f"/api/v1/tenant/memberships/{service_reader_membership_id}/role-assignments",
            tokens["shared"],
            tenant_a,
            {
                "roleCode": service_reader_role["code"],
                "scopes": [{"scopeType": "Hospital", "hospitalId": hospital_a}],
                "effectiveFromUtc": None,
                "effectiveUntilUtc": None,
                "reason": "Restrict service follow-up visibility to Hospital A.",
            },
        ),
        201,
    )
    if (
        service_reader_assignment.get("roleCode") != service_reader_role.get("code")
        or service_reader_assignment.get("status") != "Active"
        or service_reader_assignment.get("scopes") != [
            {"scopeType": "Hospital", "hospitalId": hospital_a, "departmentId": None}
        ]
    ):
        raise AssertionError(f"Service-reader assignment did not retain Hospital A scope: {service_reader_assignment!r}")

    service_reader_due = require_status(
        "Service-only operator reads the Hospital A due worklist",
        api.call(
            "GET",
            asset_service_due_route,
            tokens["asset-service-reader"],
            tenant_a,
        ),
        200,
    )
    if (
        service_reader_due.get("totalCount") != 1
        or len(service_reader_due.get("items", [])) != 1
        or service_reader_due["items"][0].get("assetId") != asset_id
        or service_reader_due["items"][0].get("nextDueOn") != "2027-06-01"
    ):
        raise AssertionError(f"Service-only reader received an unexpected due worklist: {service_reader_due!r}")

    expect_api_status(
        "Service-only operator cannot read the main asset register",
        api, "GET", asset_route, tokens["asset-service-reader"], tenant_a, 403
    )
    expect_api_status(
        "Service-only operator cannot append service history",
        api, "POST", asset_service_route, tokens["asset-service-reader"], tenant_a, 403,
        {
            "activityType": "Preventive maintenance",
            "referenceNumber": f"CI-WO-SERVICE-READER-{suffix}",
            "providerName": "Synthetic Service Partner",
            "performedOn": "2026-06-01",
            "nextDueOn": None,
            "summary": "This service-only write attempt must be denied.",
            "notes": None,
        },
    )
    expect_api_status(
        "Service-only operator cannot read sibling-hospital service follow-up",
        api, "GET", f"/api/v1/hospitals/{hospital_b}/assets/service-due",
        tokens["asset-service-reader"], tenant_a, 404
    )

    # A later append without a next-due date supersedes the older dated entry.
    superseding_service_record = require_status(
        "Append a newer service entry with no next-due date",
        api.call(
            "POST",
            asset_service_route,
            tokens["asset-inventory-manager"],
            tenant_a,
            {
                "activityType": "Corrective maintenance",
                "referenceNumber": f"CI-WO-CLEAR-{suffix}",
                "providerName": "Synthetic Service Partner",
                "performedOn": "2026-07-01",
                "nextDueOn": None,
                "summary": "Synthetic latest entry intentionally clears the previous next-due date.",
                "notes": None,
            },
        ),
        201,
    )
    due_after_clear = require_status(
        "Re-read the service worklist after the latest entry clears its next-due date",
        api.call(
            "GET",
            asset_service_due_route,
            tokens["asset-inventory-manager"],
            tenant_a,
        ),
        200,
    )
    if due_after_clear.get("totalCount") != 0 or due_after_clear.get("items"):
        raise AssertionError(
            "Service worklist retained an obsolete due date after the latest service entry cleared it: "
            f"{due_after_clear!r}"
        )

    expect_api_status(
        "Asset operator cannot access sibling hospital outside assignment scope",
        api, "GET", f"/api/v1/hospitals/{hospital_b}/assets",
        tokens["asset-inventory-manager"], tenant_a, 404
    )
    expect_api_status(
        "Asset operator cannot access sibling hospital service history",
        api, "GET", f"/api/v1/hospitals/{hospital_b}/assets/{asset_id}/service-records",
        tokens["asset-inventory-manager"], tenant_a, 404
    )
    expect_api_status(
        "Asset operator cannot access sibling hospital service-due list",
        api, "GET", f"/api/v1/hospitals/{hospital_b}/assets/service-due",
        tokens["asset-inventory-manager"], tenant_a, 404
    )
    expect_api_status(
        "Baseline FacilityViewer cannot read assets without asset.read",
        api, "GET", asset_route, tokens["facility-viewer"], tenant_a, 403
    )
    expect_api_status(
        "Baseline HospitalAdmin cannot read assets merely by delegating a custom role",
        api, "GET", asset_route, tokens["shared"], tenant_a, 403
    )
    expect_api_status(
        "Baseline HospitalAdmin cannot read asset service history without the service-read grant",
        api, "GET", asset_service_route, tokens["shared"], tenant_a, 403
    )
    expect_api_status(
        "Baseline HospitalAdmin cannot read asset service due without the service-read grant",
        api, "GET", asset_route + "/service-due", tokens["shared"], tenant_a, 403
    )
    expect_api_status(
        "Baseline HospitalAdmin cannot create asset service history without the service-record grant",
        api, "POST", asset_service_route, tokens["shared"], tenant_a, 403
    )
    tenant_admin_asset_role_attempt = api.call(
        "POST",
        roles_path,
        tokens["tenant-a-admin"],
        tenant_a,
        {
            "name": "CI TenantAdmin Asset Escalation Attempt",
            "description": "TenantAdmin cannot delegate hospital asset inventory or service-history grants.",
            "permissionCodes": sorted(asset_permission_codes),
            "reason": "Verify TenantAdmin cannot self-delegate asset permissions.",
        },
    )
    require_status("TenantAdmin cannot create an asset role", tenant_admin_asset_role_attempt, 403)

    print(
        "Verified real-Keycloak asset custom role: HospitalAdmin-only delegation, Hospital A scope, "
        "asset registration/search/update, append-only service-history create/list, service-due worklist, "
        "latest-entry due-date clearing, invalid-date rejection and baseline/cross-hospital denials."
    )


    vendor_registry_fixture = run_procurement_vendor_registry_acceptance(
        api, tokens, subjects, issuer, tenant_a, hospital_a, hospital_b, suffix
    )

    run_facility_site_registry_acceptance(
        api, tokens, subjects, issuer, tenant_a, tenant_b, hospital_a, hospital_b, suffix
    )

    department_a = create_department(
        api, tokens["shared"], tenant_a, hospital_a,
        "CI Department A", f"DA-{suffix.upper()}"
    )
    department_a_sibling = create_department(
        api, tokens["shared"], tenant_a, hospital_a,
        "CI Department A Sibling", f"DAS-{suffix.upper()}"
    )

    tenant_admin_hospital_admin = require_status(
        "TenantAdmin delegates a HospitalAdmin to exactly one Hospital",
        api.call(
            "POST",
            "/api/v1/tenant/memberships",
            tokens["tenant-a-admin"],
            tenant_a,
            {
                "issuer": issuer,
                "subject": subjects["tenant-admin-hospital-admin"],
                "role": "HospitalAdmin",
                "scopes": [{"scopeType": "Hospital", "hospitalId": hospital_a}],
            },
        ),
        201,
    )
    if (
        tenant_admin_hospital_admin.get("role") != "HospitalAdmin"
        or tenant_admin_hospital_admin.get("scopes") != [
            {"scopeType": "Hospital", "hospitalId": hospital_a, "departmentId": None}
        ]
    ):
        raise AssertionError(
            "TenantAdmin-created HospitalAdmin must be limited to one Hospital: "
            f"{tenant_admin_hospital_admin!r}"
        )

    expect_api_status(
        "TenantAdmin cannot delegate a tenant-wide HospitalAdmin",
        api,
        "POST",
        "/api/v1/tenant/memberships",
        tokens["tenant-a-admin"],
        tenant_a,
        403,
        {
            "issuer": issuer,
            "subject": subjects["tenant-admin-negative-broad-hospital-admin"],
            "role": "HospitalAdmin",
            "scopes": [{"scopeType": "Tenant"}],
        },
    )
    expect_api_status(
        "TenantAdmin cannot delegate ClinicalUser",
        api,
        "POST",
        "/api/v1/tenant/memberships",
        tokens["tenant-a-admin"],
        tenant_a,
        403,
        {
            "issuer": issuer,
            "subject": subjects["tenant-admin-negative-clinical-user"],
            "role": "ClinicalUser",
            "scopes": [{"scopeType": "Hospital", "hospitalId": hospital_a}],
        },
    )
    expect_api_status(
        "TenantAdmin cannot delegate another TenantAdmin",
        api,
        "POST",
        "/api/v1/tenant/memberships",
        tokens["tenant-a-admin"],
        tenant_a,
        403,
        {
            "issuer": issuer,
            "subject": subjects["tenant-admin-negative-tenant-admin"],
            "role": "TenantAdmin",
            "scopes": [{"scopeType": "Tenant"}],
        },
    )

    # Convert the two ClinicalUser identities only inside this isolated CI
    # database. New production memberships still require separately approved
    # clinical role authority; TenantAdmin cannot create either membership.
    seed_ci_system_role_fixture_for_acceptance(
        tenant_a, role_memberships["ClinicalUser"], "ClinicalUser",
        "Department", hospital_a, department_a
    )
    seed_ci_system_role_fixture_for_acceptance(
        tenant_a, role_memberships["ClinicalUserUnverified"], "ClinicalUser",
        "Department", hospital_a, department_a
    )

    # Catalogue/prescription custom roles can only be scoped after the tenant's
    # Hospital and Department resources exist. Baseline system-role grants were
    # checked above; these assignments are separate and synthetic.
    # The six prescription/catalogue API grants are explicit custom-role
    # permissions only. The verified doctor's clinical signing/cancellation
    # privileges are seeded independently below and never inferred from roles.
    prescription_permission_codes = {
        "medication.catalogue.read",
        "medication.catalogue.manage",
        "prescription.read",
        "prescription.manage",
        "prescription.sign",
        "prescription.cancel",
    }
    if not prescription_permission_codes.issubset(assignable_codes):
        raise AssertionError(
            "The prescription API permission catalogue is missing explicit custom-role grants: "
            f"{sorted(prescription_permission_codes - assignable_codes)!r}"
        )

    catalogue_manager_role = require_status(
        "Create governed medication catalogue manager role",
        api.call(
            "POST",
            roles_path,
            tokens["shared"],
            tenant_a,
            {
                "name": "CI Medication Catalogue Manager",
                "description": "Synthetic hospital-scoped access for the medication catalogue acceptance.",
                "permissionCodes": [
                    "medication.catalogue.read",
                    "medication.catalogue.manage",
                ],
                "reason": "Real Keycloak OPD prescription acceptance fixture.",
            },
        ),
        201,
    )
    prescription_role = require_status(
        "Create governed OPD prescription prescriber role",
        api.call(
            "POST",
            roles_path,
            tokens["shared"],
            tenant_a,
            {
                "name": "CI OPD Prescription Prescriber",
                "description": "Synthetic department-scoped draft, read, signing and cancellation API access.",
                "permissionCodes": [
                    # The read endpoint intentionally requires identity and
                    # prescription access on this same active assignment.
                    "patient.identity.read",
                    "medication.catalogue.read",
                    "prescription.read",
                    "prescription.manage",
                    "prescription.sign",
                    "prescription.cancel",
                ],
                "reason": "Real Keycloak OPD prescription acceptance fixture.",
            },
        ),
        201,
    )
    catalogue_manager_code = catalogue_manager_role.get("code")
    prescription_role_code = prescription_role.get("code")
    if not catalogue_manager_code or not prescription_role_code:
        raise AssertionError("The prescription custom-role creation responses did not include role codes.")

    catalogue_manager_assignment = require_status(
        "Assign catalogue management only at Hospital A scope",
        api.call(
            "POST",
            f"/api/v1/tenant/memberships/{role_memberships['FacilityManager']}/role-assignments",
            tokens["shared"],
            tenant_a,
            {
                "roleCode": catalogue_manager_code,
                "scopes": [{"scopeType": "Hospital", "hospitalId": hospital_a}],
                "effectiveFromUtc": None,
                "effectiveUntilUtc": None,
                "reason": "Synthetic Hospital A medication catalogue manager assignment.",
            },
        ),
        201,
    )
    prescription_assignment = require_status(
        "Assign prescription API permissions to the verified clinician's department",
        api.call(
            "POST",
            f"/api/v1/tenant/memberships/{role_memberships['ClinicalUser']}/role-assignments",
            tokens["shared"],
            tenant_a,
            {
                "roleCode": prescription_role_code,
                "scopes": [{"scopeType": "Department", "departmentId": department_a}],
                "effectiveFromUtc": None,
                "effectiveUntilUtc": None,
                "reason": "Synthetic department-scoped verified prescription author assignment.",
            },
        ),
        201,
    )
    unverified_prescription_assignment = require_status(
        "Give the unverified synthetic user API permission but no clinical authority",
        api.call(
            "POST",
            f"/api/v1/tenant/memberships/{role_memberships['ClinicalUserUnverified']}/role-assignments",
            tokens["shared"],
            tenant_a,
            {
                "roleCode": prescription_role_code,
                "scopes": [{"scopeType": "Department", "departmentId": department_a}],
                "effectiveFromUtc": None,
                "effectiveUntilUtc": None,
                "reason": "Synthetic unsigned-draft-only authorization boundary fixture.",
            },
        ),
        201,
    )
    if (
        catalogue_manager_assignment.get("status") != "Active"
        or prescription_assignment.get("status") != "Active"
        or unverified_prescription_assignment.get("status") != "Active"
        or catalogue_manager_assignment.get("scopes") != [
            {"scopeType": "Hospital", "hospitalId": hospital_a, "departmentId": None}
        ]
        or prescription_assignment.get("scopes") != [
            {"scopeType": "Department", "hospitalId": hospital_a, "departmentId": department_a}
        ]
    ):
        raise AssertionError("Prescription custom role assignments returned unexpected status or effective scope.")

    # The built-in ClinicalUser role deliberately does not grant appointment.read.
    # Give only this synthetic, reviewed CI clinician a separate Department A
    # custom-role assignment so the real-OIDC browser can exercise My appointments
    # without expanding any baseline system-role grants.
    provider_appointment_reader_role = require_status(
        "Create synthetic provider appointment-reader role",
        api.call(
            "POST",
            roles_path,
            tokens["shared"],
            tenant_a,
            {
                "name": "CI Provider Appointment Reader",
                "description": "Department-scoped read access for the signed-in provider's own appointment preview.",
                "permissionCodes": ["appointment.read"],
                "reason": "Verify the real-Keycloak My appointments provider filter.",
            },
        ),
        201,
    )
    provider_appointment_role_code = provider_appointment_reader_role.get("code")
    if (
        not provider_appointment_role_code
        or set(provider_appointment_reader_role.get("permissionCodes", [])) != {"appointment.read"}
    ):
        raise AssertionError("Provider appointment-reader role did not retain its single least-privilege grant.")
    provider_appointment_assignment = require_status(
        "Assign provider appointment read only to the verified clinician's Department A scope",
        api.call(
            "POST",
            f"/api/v1/tenant/memberships/{role_memberships['ClinicalUser']}/role-assignments",
            tokens["shared"],
            tenant_a,
            {
                "roleCode": provider_appointment_role_code,
                "scopes": [{"scopeType": "Department", "departmentId": department_a}],
                "effectiveFromUtc": None,
                "effectiveUntilUtc": None,
                "reason": "Synthetic Department A appointment-read scope for the provider worklist browser test.",
            },
        ),
        201,
    )
    if (
        provider_appointment_assignment.get("status") != "Active"
        or provider_appointment_assignment.get("scopes") != [
            {"scopeType": "Department", "hospitalId": hospital_a, "departmentId": department_a}
        ]
    ):
        raise AssertionError("Provider appointment-read assignment returned an unexpected scope.")

    # IPD request and approval permissions are separate custom-role grants.
    # The requester role is Department-scoped; the coordinator role is Hospital-scoped.
    ipd_permission_codes = {
        "inpatient.admission.request",
        "inpatient.admission.approve",
    }
    if not ipd_permission_codes.issubset(assignable_codes):
        raise AssertionError(
            "The IPD admission-request permission catalogue is missing explicit custom-role grants: "
            f"{sorted(ipd_permission_codes - assignable_codes)!r}"
        )

    ipd_request_role = require_status(
        "Create governed IPD admission requester role",
        api.call(
            "POST",
            roles_path,
            tokens["shared"],
            tenant_a,
            {
                "name": "CI IPD Admission Requester",
                "description": "Department-scoped permission for a verified clinician to request admission.",
                "permissionCodes": ["inpatient.admission.request"],
                "reason": "Real Keycloak OPD-to-IPD admission acceptance fixture.",
            },
        ),
        201,
    )
    ipd_approval_role = require_status(
        "Create governed IPD admission coordinator role",
        api.call(
            "POST",
            roles_path,
            tokens["shared"],
            tenant_a,
            {
                "name": "CI IPD Admission Coordinator",
                "description": "Hospital-scoped permission to approve or reject admission requests.",
                "permissionCodes": ["inpatient.admission.approve"],
                "reason": "Real Keycloak OPD-to-IPD admission acceptance fixture.",
            },
        ),
        201,
    )
    ipd_request_role_code = ipd_request_role.get("code")
    ipd_approval_role_code = ipd_approval_role.get("code")
    if not ipd_request_role_code or not ipd_approval_role_code:
        raise AssertionError("IPD custom-role creation did not return role codes.")

    ipd_request_assignment = require_status(
        "Assign IPD request permission to the verified clinician's department",
        api.call(
            "POST",
            f"/api/v1/tenant/memberships/{role_memberships['ClinicalUser']}/role-assignments",
            tokens["shared"],
            tenant_a,
            {
                "roleCode": ipd_request_role_code,
                "scopes": [{"scopeType": "Department", "departmentId": department_a}],
                "effectiveFromUtc": None,
                "effectiveUntilUtc": None,
                "reason": "Synthetic verified clinician may request admission only from Department A.",
            },
        ),
        201,
    )
    ipd_coordinator_membership = require_status(
        "Create separate real Keycloak hospital admission coordinator membership",
        api.call(
            "POST",
            "/api/v1/tenant/memberships",
            tokens["tenant-a-admin"],
            tenant_a,
            {
                "issuer": issuer,
                "subject": subjects["ipd-coordinator"],
                "role": "FacilityViewer",
                "scopes": [{"scopeType": "Hospital", "hospitalId": hospital_a}],
            },
        ),
        201,
    )
    ipd_coordinator_assignment = require_status(
        "Assign IPD approval permission only at Hospital A scope",
        api.call(
            "POST",
            f"/api/v1/tenant/memberships/{ipd_coordinator_membership['id']}/role-assignments",
            tokens["shared"],
            tenant_a,
            {
                "roleCode": ipd_approval_role_code,
                "scopes": [{"scopeType": "Hospital", "hospitalId": hospital_a}],
                "effectiveFromUtc": None,
                "effectiveUntilUtc": None,
                "reason": "Separate Hospital A admission coordinator approval assignment.",
            },
        ),
        201,
    )
    if (
        ipd_request_assignment.get("status") != "Active"
        or ipd_request_assignment.get("scopes") != [
            {"scopeType": "Department", "hospitalId": hospital_a, "departmentId": department_a}
        ]
        or ipd_coordinator_assignment.get("status") != "Active"
        or ipd_coordinator_assignment.get("scopes") != [
            {"scopeType": "Hospital", "hospitalId": hospital_a, "departmentId": None}
        ]
    ):
        raise AssertionError("IPD requester/coordinator assignments returned unexpected effective scopes.")

    # Only the first synthetic ClinicalUser is an explicitly reviewed doctor.
    # The second membership intentionally has no provider link, credential or
    # privilege and exercises the real-Keycloak deny path.
    clinical_staff_profile_id = seed_verified_clinician_for_ci(
        tenant_a,
        hospital_a,
        department_a,
        issuer,
        subjects["clinical-user"],
        subjects["tenant-a-admin"],
        subjects["shared"],
        suffix,
    )

    # Create one real tenant-owned staff profile so every clinician endpoint is
    # exercised against an existing parent resource. The authorization check
    # must still fail closed because no production role receives the new
    # clinician permission codes until clinical/security approval is recorded.
    today = datetime.now(timezone.utc).date()
    clinician_staff = require_status(
        "Create synthetic clinician staff profile for real-OIDC authorization checks",
        api.call(
            "POST",
            "/api/v1/staff",
            tokens["shared"],
            tenant_a,
            {
                "staffCode": f"CI-CLIN-{suffix.upper()}",
                "givenName": "Synthetic",
                "middleName": None,
                "familyName": "Clinician",
                "providerDesignation": "Consultant",
                "hospitalId": hospital_a,
                "departmentId": department_a,
                "effectiveFrom": today.isoformat(),
            },
        ),
        201,
    )
    clinician_staff_id = clinician_staff["id"]
    fake_link_id = "00000000-0000-0000-0000-000000000101"
    fake_evidence_id = "00000000-0000-0000-0000-000000000102"
    fake_privilege_id = "00000000-0000-0000-0000-000000000103"
    fake_identity_id = "00000000-0000-0000-0000-000000000104"
    clinician_review_reason = "real-oidc-fail-closed-ci"
    clinician_until = (today + timedelta(days=365)).isoformat()
    clinician_prefix = f"/api/v1/staff/{clinician_staff_id}/clinical"
    clinician_operations = [
        ("GET", f"{clinician_prefix}/identity-links", None, "list clinician identity links"),
        ("POST", f"{clinician_prefix}/identity-links", {
            "userIdentityId": fake_identity_id,
            "reasonCode": clinician_review_reason,
        }, "request clinician identity link"),
        ("POST", f"{clinician_prefix}/identity-links/{fake_link_id}/approve", {
            "reasonCode": clinician_review_reason,
        }, "approve clinician identity link"),
        ("POST", f"{clinician_prefix}/identity-links/{fake_link_id}/reject", {
            "reasonCode": clinician_review_reason,
        }, "reject clinician identity link"),
        ("POST", f"{clinician_prefix}/identity-links/{fake_link_id}/revoke", {
            "reasonCode": clinician_review_reason,
        }, "revoke clinician identity link"),
        ("GET", f"{clinician_prefix}/credentials", None, "list clinician credential evidence"),
        ("POST", f"{clinician_prefix}/credentials", {
            "evidenceReference": "synthetic-credential-evidence-reference-0001",
            "evidenceType": "ProfessionalRegistration",
            "issuingAuthority": "SyntheticTestAuthority",
            "validFrom": today.isoformat(),
            "validUntil": clinician_until,
        }, "register clinician credential evidence"),
        ("POST", f"{clinician_prefix}/credentials/{fake_evidence_id}/review", {
            "verified": True,
            "reasonCode": clinician_review_reason,
        }, "review clinician credential evidence"),
        ("POST", f"{clinician_prefix}/credentials/{fake_evidence_id}/revoke", {
            "reasonCode": clinician_review_reason,
        }, "revoke clinician credential evidence"),
        ("GET", f"{clinician_prefix}/privileges", None, "list clinical privileges"),
        ("POST", f"{clinician_prefix}/privileges", {
            "hospitalId": hospital_a,
            "departmentId": department_a,
            "capabilityCode": "opd.encounter.sign",
            "effectiveFrom": today.isoformat(),
            "effectiveUntil": clinician_until,
            "reasonCode": clinician_review_reason,
        }, "request clinical privilege"),
        ("POST", f"{clinician_prefix}/privileges/{fake_privilege_id}/review", {
            "status": "Active",
            "reasonCode": clinician_review_reason,
        }, "review clinical privilege"),
    ]
    real_oidc_clinician_actors = {
        "TenantAdmin": tokens["tenant-a-admin"],
        "HospitalAdmin": tokens["shared"],
        "FacilityManager": tokens["facility-manager"],
        "FacilityViewer": tokens["facility-viewer"],
        "PatientRegistrar": tokens["patient-registrar"],
        "ClinicalUser": tokens["clinical-user"],
        "ClinicalUserUnverified": tokens["clinical-unverified"],
        # This identity is also a PlatformOperator, but its explicit Tenant A
        # membership remains FacilityViewer and does not imply clinical rights.
        "PlatformOperator+FacilityViewer": tokens["platform"],
    }
    for role_name, role_token in real_oidc_clinician_actors.items():
        for method, route, payload, operation in clinician_operations:
            expect_api_status(
                f"{role_name} cannot {operation} before clinician permissions are approved",
                api,
                method,
                route,
                role_token,
                tenant_a,
                403,
                payload,
            )

    print(
        "Verified seven real Keycloak identity/role contexts (including verified and unverified "
        "ClinicalUser identities) receive HTTP 403 on all 12 clinician identity, credential and "
        "privilege-management routes; default roles still cannot manage clinician metadata."
    )

    # Add one explicit custom role for the real-browser clinician governance flow.
    # The API #195 combined candidate must allow these seven permissions only through
    # a separately created custom role; no baseline system role is expanded.
    clinician_governance_role_permissions = sorted({
        "membership.manage",
        "staff.read",
        "staff.manage",
        *clinician_governance_permission_codes,
    })
    clinician_governance_role = require_status(
        "Create tenant-wide clinician governance reviewer custom role",
        api.call(
            "POST",
            roles_path,
            tokens["shared"],
            tenant_a,
            {
                "name": "CI Clinician Governance Reviewer",
                "description": "Synthetic real-Keycloak identity, credential and privilege workflow role.",
                "permissionCodes": clinician_governance_role_permissions,
                "reason": "Provision isolated real-OIDC clinician governance browser acceptance.",
            },
        ),
        201,
    )
    clinician_governance_role_code = clinician_governance_role.get("code")
    if (
        not clinician_governance_role_code
        or clinician_governance_role.get("isSystem") is not False
        or set(clinician_governance_role.get("permissionCodes", []))
        != set(clinician_governance_role_permissions)
    ):
        raise AssertionError(
            f"Clinician governance custom role returned an unexpected representation: {clinician_governance_role!r}"
        )

    clinician_reviewer_membership_id = create_membership(
        api,
        tokens["tenant-a-admin"],
        tenant_a,
        issuer,
        subjects["clinician-reviewer"],
        "FacilityViewer",
    )
    clinician_requester_membership_id = create_membership(
        api,
        tokens["tenant-a-admin"],
        tenant_a,
        issuer,
        subjects["clinician-requester"],
        "FacilityViewer",
    )
    # Keep the API's self-assignment protection explicit: the legacy HospitalAdmin
    # must not grant a custom role to its own membership. A separate reviewer
    # identity is assigned below by that administrator.
    expect_api_status(
        "HospitalAdmin cannot assign a custom role to its own membership",
        api,
        "POST",
        f"/api/v1/tenant/memberships/{membership_a}/role-assignments",
        tokens["shared"],
        tenant_a,
        409,
        {
            "roleCode": clinician_governance_role_code,
            "scopes": [{"scopeType": "Tenant"}],
            "effectiveFromUtc": None,
            "effectiveUntilUtc": None,
            "reason": "Synthetic CI self-assignment must remain prohibited.",
        },
    )
    assignment = require_status(
        "Assign clinician governance custom role to independent clinician reviewer",
        api.call(
            "POST",
            f"/api/v1/tenant/memberships/{clinician_reviewer_membership_id}/role-assignments",
            tokens["shared"],
            tenant_a,
            {
                "roleCode": clinician_governance_role_code,
                "scopes": [{"scopeType": "Tenant"}],
                "effectiveFromUtc": None,
                "effectiveUntilUtc": None,
                "reason": "Synthetic CI independent reviewer assignment.",
            },
        ),
        201,
    )
    if assignment.get("status") != "Active" or not any(
        scope.get("scopeType") == "Tenant" for scope in assignment.get("scopes", [])
    ):
        raise AssertionError(f"Clinician governance reviewer assignment was not active tenant-wide: {assignment!r}")

    requester_assignment = require_status(
        "Assign clinician governance custom role to independent clinician requester",
        api.call(
            "POST",
            f"/api/v1/tenant/memberships/{clinician_requester_membership_id}/role-assignments",
            tokens["shared"],
            tenant_a,
            {
                "roleCode": clinician_governance_role_code,
                "scopes": [{"scopeType": "Tenant"}],
                "effectiveFromUtc": None,
                "effectiveUntilUtc": None,
                "reason": "Synthetic CI independent requester assignment.",
            },
        ),
        201,
    )
    if requester_assignment.get("status") != "Active" or not any(
        scope.get("scopeType") == "Tenant" for scope in requester_assignment.get("scopes", [])
    ):
        raise AssertionError(f"Clinician governance requester assignment was not active tenant-wide: {requester_assignment!r}")

    # The unverified clinical-user membership is intentionally not linked to any staff
    # profile by the earlier seed. Resolve its opaque global identity key through the
    # tenant membership endpoint (never by email, display name or subject matching in UI).
    tenant_member_directory = require_status(
        "Read tenant member directory for the clinician governance account selector",
        api.call(
            "GET",
            "/api/v1/tenant/memberships?page=1&pageSize=100",
            tokens["shared"],
            tenant_a,
        ),
        200,
    )
    target_membership = next(
        (
            item for item in tenant_member_directory.get("items", [])
            if item.get("subject") == subjects["clinical-unverified"] and item.get("isActive") is True
        ),
        None,
    )
    clinician_governance_target_identity_id = target_membership.get("userIdentityId") if target_membership else None
    if not clinician_governance_target_identity_id:
        raise AssertionError("The tenant member directory did not return the unlinked account's opaque identity key.")

    # Exercise M3 tenant invitations using a real Keycloak-issued access token.
    invitee_claims = decode_jwt_payload(tokens["invitation-user"])
    invitation_email = invitee_claims.get("email")
    if not invitation_email or invitee_claims.get("email_verified") is not True:
        raise AssertionError(
            f"The synthetic invitation identity must have one verified email claim: {invitee_claims!r}"
        )

    invitation = require_status(
        "Create a Development-only tenant invitation with two independent role scopes",
        api.call(
            "POST",
            "/api/v1/tenant/invitations",
            tokens["tenant-a-admin"],
            tenant_a,
            {
                "invitedEmail": invitation_email,
                "roleAssignments": [
                    {
                        "roleCode": "FacilityViewer",
                        "scopes": [{"scopeType": "Hospital", "hospitalId": hospital_a}],
                        "effectiveFromUtc": None,
                        "effectiveUntilUtc": None,
                    },
                    {
                        "roleCode": "FacilityManager",
                        "scopes": [{"scopeType": "Department", "departmentId": department_a}],
                        "effectiveFromUtc": None,
                        "effectiveUntilUtc": None,
                    },
                ],
                "expiresAtUtc": None,
                "reason": "Real Keycloak M3 multi-role invitation acceptance",
                "idempotencyKey": f"ci-invitation-{suffix}",
            },
        ),
        201,
    )
    invitation_id = invitation.get("id")
    invitation_secret = invitation.get("localSecret")
    if (
        not invitation_id
        or invitation.get("status") != "Pending"
        or invitation.get("deliveryStatus") != "DevelopmentHandOff"
        or not invitation_secret
        or len(invitation_secret) < 40
        or "secretHash" in invitation
        or len(invitation.get("roleAssignments", [])) != 2
    ):
        raise AssertionError(
            f"Local invitation hand-off returned an unexpected safe representation: {invitation!r}"
        )

    # A verified email that does not match the invitation must not consume
    # its secret. The same user can then accept with the correct email.
    expect_api_status(
        "A different verified Keycloak email cannot accept the invitation",
        api,
        "POST",
        "/api/v1/invitations/accept",
        tokens["facility-viewer"],
        None,
        403,
        {"secret": invitation_secret},
    )

    accepted_invitation = require_status(
        "Accept the tenant invitation with the exact verified Keycloak email and subject",
        api.call(
            "POST",
            "/api/v1/invitations/accept",
            tokens["invitation-user"],
            payload={"secret": invitation_secret},
        ),
        201,
    )
    if (
        accepted_invitation.get("invitationId") != invitation_id
        or accepted_invitation.get("tenantId") != tenant_a
        or accepted_invitation.get("membershipCreated") is not True
        or set(accepted_invitation.get("assignedRoles", [])) != {"FacilityViewer", "FacilityManager"}
    ):
        raise AssertionError(
            f"Invitation acceptance did not create the requested independent roles: {accepted_invitation!r}"
        )

    # Reuse is a conflict. A mismatch attempt above did not use the one-time
    # secret; only this first valid acceptance changes the invitation status.
    expect_api_status(
        "An accepted invitation secret cannot be reused",
        api,
        "POST",
        "/api/v1/invitations/accept",
        tokens["invitation-user"],
        None,
        409,
        {"secret": invitation_secret},
    )

    invitee_contexts = require_status(
        "Read the invited user's tenant context",
        api.call("GET", "/api/v1/me/tenant-contexts?page=1&pageSize=50", tokens["invitation-user"]),
        200,
    )
    invitee_context = next(
        (item for item in invitee_contexts.get("items", []) if item.get("tenantId") == tenant_a),
        None,
    )
    if invitee_context is None:
        raise AssertionError(f"The invited identity has no active Tenant A context: {invitee_contexts!r}")

    expect_api_status(
        "The invited FacilityViewer assignment grants Hospital A reads",
        api, "GET", "/api/v1/hospitals", tokens["invitation-user"], tenant_a, 200
    )
    expect_api_status(
        "The invited FacilityManager assignment grants writes in Department A",
        api,
        "POST",
        f"/api/v1/departments/{department_a}/wards",
        tokens["invitation-user"],
        tenant_a,
        201,
        {"name": "CI Invitation Department Ward"},
    )
    expect_api_status(
        "A FacilityManager assignment cannot write outside its own Department (non-disclosing 404)",
        api,
        "POST",
        f"/api/v1/departments/{department_a_sibling}/wards",
        tokens["invitation-user"],
        tenant_a,
        404,
        {"name": "CI Forbidden Invitation Sibling Ward"},
    )
    expect_api_status(
        "Invitation-derived roles do not grant patient registration",
        api,
        "POST",
        f"/api/v1/hospitals/{hospital_a}/patients",
        tokens["invitation-user"],
        tenant_a,
        403,
        {
            "givenName": "CI",
            "middleName": None,
            "familyName": "InvitationBoundary",
            "dateOfBirth": "1990-01-02",
        },
    )

    accepted_assignment_list = require_status(
        "Read invitation-created role assignments from tenant administration",
        api.call(
            "GET",
            f"/api/v1/tenant/memberships/{accepted_invitation['membershipId']}/role-assignments",
            tokens["tenant-a-admin"],
            tenant_a,
        ),
        200,
    )
    accepted_role_codes = {item.get("roleCode") for item in accepted_assignment_list}
    if not {"FacilityViewer", "FacilityManager"}.issubset(accepted_role_codes):
        raise AssertionError(
            f"The accepted membership is missing an independently requested role: {accepted_assignment_list!r}"
        )

    invitation_list = require_status(
        "Read the invitation's accepted lifecycle state",
        api.call("GET", "/api/v1/tenant/invitations?page=1&pageSize=50", tokens["tenant-a-admin"], tenant_a),
        200,
    )
    accepted_record = next(
        (item for item in invitation_list.get("items", []) if item.get("id") == invitation_id),
        None,
    )
    if (
        accepted_record is None
        or accepted_record.get("status") != "Accepted"
        or accepted_record.get("deliveryStatus") != "NotConfigured"
        or accepted_record.get("localSecret") is not None
    ):
        raise AssertionError(
            "The accepted invitation list projection must retain lifecycle state without exposing the one-time hand-off secret: "
            f"{invitation_list!r}"
        )

    print(
        "Verified real-Keycloak invitation hand-off, verified-email/subject binding, single-use acceptance, "
        "two independent roles, same-assignment Department write scope, patient denial and accepted audit lifecycle."
    )

    # Exercise the invitation management lifecycle using a second synthetic
    # identity. This one is intentionally not accepted: the test verifies
    # pending -> resent -> revoked in PostgreSQL without sending email.
    lifecycle_invitee_claims = decode_jwt_payload(tokens["invitation-lifecycle"])
    lifecycle_invitee_email = lifecycle_invitee_claims.get("email")
    if not lifecycle_invitee_email or lifecycle_invitee_claims.get("email_verified") is not True:
        raise AssertionError(
            "The invitation lifecycle identity must have exactly one verified synthetic email claim."
        )

    lifecycle_invitation = require_status(
        "Create a synthetic pending invitation for resend/revoke acceptance",
        api.call(
            "POST",
            "/api/v1/tenant/invitations",
            tokens["tenant-a-admin"],
            tenant_a,
            {
                "invitedEmail": lifecycle_invitee_email,
                "roleAssignments": [
                    {
                        "roleCode": "FacilityViewer",
                        "scopes": [{"scopeType": "Hospital", "hospitalId": hospital_a}],
                        "effectiveFromUtc": None,
                        "effectiveUntilUtc": None,
                    },
                ],
                "expiresAtUtc": None,
                "reason": "Real Keycloak invitation resend/revoke lifecycle acceptance",
                "idempotencyKey": f"ci-invitation-lifecycle-{suffix}",
            },
        ),
        201,
    )
    lifecycle_invitation_id = lifecycle_invitation.get("id")
    original_lifecycle_secret = lifecycle_invitation.get("localSecret")
    if (
        not lifecycle_invitation_id
        or lifecycle_invitation.get("status") != "Pending"
        or lifecycle_invitation.get("deliveryStatus") != "DevelopmentHandOff"
        or not original_lifecycle_secret
        or len(original_lifecycle_secret) < 40
        or "secretHash" in lifecycle_invitation
    ):
        raise AssertionError(
            f"New invitation lifecycle response exposed unexpected data or state: {lifecycle_invitation!r}"
        )

    resent_lifecycle_invitation = require_status(
        "Resend a pending invitation and rotate its one-time secret",
        api.call(
            "POST",
            f"/api/v1/tenant/invitations/{lifecycle_invitation_id}/resend",
            tokens["tenant-a-admin"],
            tenant_a,
            {"reason": "Rotate the synthetic invitation hand-off secret."},
        ),
        200,
    )
    rotated_lifecycle_secret = resent_lifecycle_invitation.get("localSecret")
    if (
        resent_lifecycle_invitation.get("id") != lifecycle_invitation_id
        or resent_lifecycle_invitation.get("status") != "Pending"
        or resent_lifecycle_invitation.get("deliveryStatus") != "DevelopmentHandOff"
        or not rotated_lifecycle_secret
        or len(rotated_lifecycle_secret) < 40
        or rotated_lifecycle_secret == original_lifecycle_secret
        or "secretHash" in resent_lifecycle_invitation
    ):
        raise AssertionError(
            f"Resend did not rotate the one-time secret safely: {resent_lifecycle_invitation!r}"
        )

    revoked_lifecycle_invitation = require_status(
        "Revoke the resent pending invitation",
        api.call(
            "POST",
            f"/api/v1/tenant/invitations/{lifecycle_invitation_id}/revoke",
            tokens["tenant-a-admin"],
            tenant_a,
            {"reason": "The synthetic invitation is no longer required."},
        ),
        200,
    )
    if (
        revoked_lifecycle_invitation.get("id") != lifecycle_invitation_id
        or revoked_lifecycle_invitation.get("status") != "Revoked"
        or revoked_lifecycle_invitation.get("localSecret") is not None
    ):
        raise AssertionError(
            f"Invitation revoke did not persist the terminal state safely: {revoked_lifecycle_invitation!r}"
        )

    lifecycle_list = require_status(
        "Verify resent/revoked invitation lifecycle persisted in the tenant list",
        api.call(
            "GET",
            "/api/v1/tenant/invitations?page=1&pageSize=50",
            tokens["tenant-a-admin"],
            tenant_a,
        ),
        200,
    )
    lifecycle_record = next(
        (item for item in lifecycle_list.get("items", []) if item.get("id") == lifecycle_invitation_id),
        None,
    )
    if (
        lifecycle_record is None
        or lifecycle_record.get("status") != "Revoked"
        or lifecycle_record.get("deliveryStatus") != "NotConfigured"
        or lifecycle_record.get("localSecret") is not None
    ):
        raise AssertionError(
            "The tenant invitation list must retain the revoked lifecycle while withholding transient hand-off delivery state and secret: "
            f"{lifecycle_list!r}"
        )

    print(
        "Verified real-Keycloak tenant invitation create/resend/revoke: one-time secret rotation, "
        "explicit Development hand-off without email, and persisted Revoked state."
    )

    # Exercise M2 independent role assignments against real Keycloak-issued
    # tokens and the same PostgreSQL-backed tenant used by the full-stack suite.
    # The target starts as a tenant-wide FacilityViewer. Its extra
    # FacilityManager assignment is deliberately restricted to one Department.
    assignment_membership_id = role_memberships["FacilityViewer"]
    assignment_path = f"/api/v1/tenant/memberships/{assignment_membership_id}/role-assignments"
    created_assignment = require_status(
        "Create independently scoped FacilityManager assignment",
        api.call(
            "POST",
            assignment_path,
            tokens["tenant-a-admin"],
            tenant_a,
            {
                "roleCode": "FacilityManager",
                "scopes": [{"scopeType": "Department", "departmentId": department_a}],
                "effectiveFromUtc": None,
                "effectiveUntilUtc": None,
                "reason": "Real Keycloak M2 independent role assignment acceptance",
            },
        ),
        201,
    )
    assignment_id = created_assignment.get("id")
    if (
        not assignment_id
        or created_assignment.get("roleCode") != "FacilityManager"
        or created_assignment.get("status") != "Active"
        or created_assignment.get("scopes") != [
            {"scopeType": "Department", "hospitalId": hospital_a, "departmentId": department_a}
        ]
    ):
        raise AssertionError(
            f"Independent role assignment creation returned an unexpected representation: {created_assignment!r}"
        )

    assignment_list = require_status(
        "List independent role assignments for a membership",
        api.call("GET", assignment_path, tokens["tenant-a-admin"], tenant_a),
        200,
    )
    assignment_roles = {item.get("roleCode") for item in assignment_list if isinstance(item, dict)}
    if not {"FacilityViewer", "FacilityManager"}.issubset(assignment_roles):
        raise AssertionError(
            f"The membership should expose both independent assignments: {assignment_list!r}"
        )
    viewer_assignment = next(item for item in assignment_list if item.get("roleCode") == "FacilityViewer")
    manager_assignment = next(item for item in assignment_list if item.get("id") == assignment_id)
    if viewer_assignment.get("scopes") != [{"scopeType": "Tenant", "hospitalId": None, "departmentId": None}]:
        raise AssertionError(f"The original FacilityViewer assignment scope changed: {viewer_assignment!r}")
    if manager_assignment.get("scopes") != [
        {"scopeType": "Department", "hospitalId": hospital_a, "departmentId": department_a}
    ]:
        raise AssertionError(f"The FacilityManager assignment borrowed an unrelated scope: {manager_assignment!r}")

    # The compatibility endpoint must not rewrite a role already represented
    # by an independent assignment.
    legacy_update = api.call(
        "PUT",
        f"/api/v1/tenant/memberships/{assignment_membership_id}",
        tokens["tenant-a-admin"],
        tenant_a,
        {
            "role": "FacilityManager",
            "scopes": [{"scopeType": "Tenant"}],
        },
    )
    require_status(
        "Legacy role-change adapter cannot overwrite an independent role assignment",
        legacy_update,
        409,
    )
    legacy_scope_update = api.call(
        "PUT",
        f"/api/v1/tenant/memberships/{assignment_membership_id}",
        tokens["tenant-a-admin"],
        tenant_a,
        {
            "role": "FacilityViewer",
            "scopes": [{"scopeType": "Hospital", "hospitalId": hospital_a}],
        },
    )
    require_status(
        "Legacy scope-only update cannot rewrite one assignment when the membership has multiple roles",
        legacy_scope_update,
        409,
    )

    # Permission and scope must come from the same assignment: the broad
    # FacilityViewer Tenant scope must not lend write permission to sibling
    # departments when FacilityManager is assigned only to Department A.
    ward_a = require_status(
        "Department-scoped FacilityManager can create a ward in its Department",
        api.call(
            "POST",
            f"/api/v1/departments/{department_a}/wards",
            tokens["facility-viewer"],
            tenant_a,
            {"name": "CI Assignment Ward A"},
        ),
        201,
    )
    expect_api_status(
        "Department-scoped FacilityManager cannot create a ward in a sibling Department",
        api,
        "POST",
        f"/api/v1/departments/{department_a_sibling}/wards",
        tokens["facility-viewer"],
        tenant_a,
        404,
        {"name": "CI Forbidden Assignment Ward"},
    )

    updated_assignment = require_status(
        "Update only the independent assignment's Department scope",
        api.call(
            "PUT",
            f"{assignment_path}/{assignment_id}/scopes",
            tokens["tenant-a-admin"],
            tenant_a,
            {
                "scopes": [{"scopeType": "Department", "departmentId": department_a_sibling}],
                "reason": "Move FacilityManager assignment to the sibling Department",
            },
        ),
        200,
    )
    if updated_assignment.get("scopes") != [
        {"scopeType": "Department", "hospitalId": hospital_a, "departmentId": department_a_sibling}
    ]:
        raise AssertionError(f"Assignment scope update returned an unexpected representation: {updated_assignment!r}")

    expect_api_status(
        "Updated assignment no longer grants Department A write access",
        api,
        "POST",
        f"/api/v1/departments/{department_a}/wards",
        tokens["facility-viewer"],
        tenant_a,
        404,
        {"name": "CI Forbidden Assignment Ward After Scope Move"},
    )
    ward_sibling = require_status(
        "Updated FacilityManager assignment grants Department B write access",
        api.call(
            "POST",
            f"/api/v1/departments/{department_a_sibling}/wards",
            tokens["facility-viewer"],
            tenant_a,
            {"name": "CI Assignment Ward B"},
        ),
        201,
    )

    revoked_assignment = require_status(
        "Revoke one independent role assignment without deactivating membership",
        api.call(
            "POST",
            f"{assignment_path}/{assignment_id}/revoke",
            tokens["tenant-a-admin"],
            tenant_a,
            {"reason": "Real Keycloak M2 assignment revocation acceptance"},
        ),
        200,
    )
    if revoked_assignment.get("status") != "Revoked":
        raise AssertionError(f"Independent assignment was not retained as revoked history: {revoked_assignment!r}")

    assignment_history = require_status(
        "Read persisted before/after history for the independent assignment",
        api.call(
            "GET",
            f"{assignment_path}/{assignment_id}/history?page=1&pageSize=10",
            tokens["tenant-a-admin"],
            tenant_a,
        ),
        200,
    )
    history_items = assignment_history.get("items", [])
    if assignment_history.get("totalCount") != 3 or [
        item.get("action") for item in history_items
    ] != ["Created", "ScopesUpdated", "Revoked"]:
        raise AssertionError(
            f"Expected Created, ScopesUpdated and Revoked audit history: {assignment_history!r}"
        )

    created_history, scope_history, revoked_history = history_items
    expected_department_a = [{
        "scopeType": "Department",
        "hospitalId": hospital_a,
        "departmentId": department_a,
    }]
    expected_department_sibling = [{
        "scopeType": "Department",
        "hospitalId": hospital_a,
        "departmentId": department_a_sibling,
    }]
    if (
        created_history.get("previousState") is not None
        or created_history.get("newState", {}).get("roleCode") != "FacilityManager"
        or created_history.get("newState", {}).get("status") != "Active"
        or created_history.get("newState", {}).get("scopes") != expected_department_a
        or created_history.get("actorIssuer") != issuer
        or created_history.get("actorSubject") != subjects["tenant-a-admin"]
        or created_history.get("reason") != "Real Keycloak M2 independent role assignment acceptance"
    ):
        raise AssertionError(
            f"Unexpected role assignment creation snapshot or actor: {created_history!r}"
        )

    if (
        scope_history.get("previousState", {}).get("scopes") != expected_department_a
        or scope_history.get("newState", {}).get("scopes") != expected_department_sibling
        or scope_history.get("action") != "ScopesUpdated"
        or scope_history.get("reason") != "Move FacilityManager assignment to the sibling Department"
    ):
        raise AssertionError(
            f"Unexpected role assignment scope-change snapshots: {scope_history!r}"
        )

    if (
        revoked_history.get("previousState", {}).get("status") != "Active"
        or revoked_history.get("newState", {}).get("status") != "Revoked"
        or revoked_history.get("newState", {}).get("scopes") != expected_department_sibling
        or revoked_history.get("action") != "Revoked"
        or revoked_history.get("reason") != "Real Keycloak M2 assignment revocation acceptance"
        or revoked_history.get("actorIssuer") != issuer
        or revoked_history.get("actorSubject") != subjects["tenant-a-admin"]
    ):
        raise AssertionError(
            f"Unexpected role assignment revocation snapshots or actor: {revoked_history!r}"
        )

    expect_api_status(
        "Revoked FacilityManager assignment no longer grants Department B write access",
        api,
        "POST",
        f"/api/v1/departments/{department_a_sibling}/wards",
        tokens["facility-viewer"],
        tenant_a,
        403,
        {"name": "CI Forbidden Assignment Ward After Revoke"},
    )

    # Verify explicit expiry separately from revocation. The historical
    # effective period is already past, so marking the assignment Expired is
    # valid while it remains independent from the active membership.
    now = datetime.now(timezone.utc)
    expired_assignment = require_status(
        "Create a time-bounded role assignment for expiry acceptance",
        api.call(
            "POST",
            assignment_path,
            tokens["tenant-a-admin"],
            tenant_a,
            {
                "roleCode": "FacilityManager",
                "scopes": [{"scopeType": "Department", "departmentId": department_a}],
                "effectiveFromUtc": (now - timedelta(hours=2)).isoformat(),
                "effectiveUntilUtc": (now - timedelta(hours=1)).isoformat(),
                "reason": "Real Keycloak M2 assignment expiry acceptance",
            },
        ),
        201,
    )
    expired_assignment_id = expired_assignment.get("id")
    if not expired_assignment_id:
        raise AssertionError(f"Expiry test assignment creation returned no ID: {expired_assignment!r}")
    expired_result = require_status(
        "Expire an assignment after its effective end",
        api.call(
            "POST",
            f"{assignment_path}/{expired_assignment_id}/expire",
            tokens["tenant-a-admin"],
            tenant_a,
            {"reason": "Real Keycloak M2 assignment expiry acceptance"},
        ),
        200,
    )
    if expired_result.get("status") != "Expired":
        raise AssertionError(f"Independent role assignment was not retained as expired history: {expired_result!r}")

    final_assignment_list = require_status(
        "Verify role assignment history remains independent from membership lifecycle",
        api.call("GET", assignment_path, tokens["tenant-a-admin"], tenant_a),
        200,
    )
    if not any(item.get("status") == "Revoked" and item.get("id") == assignment_id for item in final_assignment_list):
        raise AssertionError(f"Revoked assignment history is missing: {final_assignment_list!r}")
    if not any(item.get("status") == "Expired" and item.get("id") == expired_assignment_id for item in final_assignment_list):
        raise AssertionError(f"Expired assignment history is missing: {final_assignment_list!r}")
    membership_contexts = require_status(
        "Verify FacilityViewer membership remains active after independent assignment lifecycle",
        api.call("GET", "/api/v1/me/tenant-contexts?page=1&pageSize=50", tokens["facility-viewer"]),
        200,
    )
    facility_viewer_context = next(
        (item for item in membership_contexts.get("items", []) if item.get("tenantId") == tenant_a),
        None,
    )
    if (
        facility_viewer_context is None
        or facility_viewer_context.get("role") != "FacilityViewer"
        or facility_viewer_context.get("permissions") != ["facility.read"]
    ):
        raise AssertionError(
            f"Revoking/expiring independent assignments changed the legacy membership access: {membership_contexts!r}"
        )

    print(
        "Verified real-Keycloak independent assignments, same-assignment permission/scope enforcement, "
        "legacy compatibility, scope update, revocation, expiry and append-only before/after assignment history."
    )

    department_b = create_department(
        api, tokens["tenant-b-admin"], tenant_b, hospital_b,
        "CI Department B", f"DB-{suffix.upper()}"
    )

    # FacilityViewer is a facility-read-only role. Prove the API rejects
    # patient registration even when called directly with a valid Keycloak token.
    expect_api_status(
        "FacilityViewer cannot register a patient",
        api,
        "POST",
        f"/api/v1/hospitals/{hospital_b}/patients",
        tokens["shared"],
        tenant_b,
        403,
        {
            "givenName": "CI Forbidden",
            "middleName": None,
            "familyName": "FacilityViewer",
            "dateOfBirth": "1990-01-02",
        },
    )

    expect_api_status(
        "FacilityViewer cannot search patients",
        api,
        "GET",
        f"/api/v1/hospitals/{hospital_b}/patients?page=1&pageSize=25",
        tokens["shared"],
        tenant_b,
        403,
    )
    expect_api_status(
        "FacilityViewer cannot read patient identity details",
        api,
        "GET",
        f"/api/v1/hospitals/{hospital_b}/patients/00000000-0000-0000-0000-000000000000",
        tokens["shared"],
        tenant_b,
        403,
    )
    expect_api_status(
        "FacilityViewer cannot search department-scoped patients",
        api,
        "GET",
        f"/api/v1/hospitals/{hospital_b}/patients/departments/{department_b}/patients?page=1&pageSize=25",
        tokens["shared"],
        tenant_b,
        403,
    )
    expect_api_status(
        "FacilityViewer cannot read department-scoped patient identity details",
        api,
        "GET",
        f"/api/v1/hospitals/{hospital_b}/patients/departments/{department_b}/patients/00000000-0000-0000-0000-000000000000",
        tokens["shared"],
        tenant_b,
        403,
    )

    expect_api_status(
        "FacilityViewer cannot run patient duplicate review",
        api,
        "POST",
        f"/api/v1/hospitals/{hospital_b}/patients/duplicate-candidates",
        tokens["shared"],
        tenant_b,
        403,
        {
            "givenName": "CI Forbidden",
            "middleName": None,
            "familyName": "FacilityViewer",
            "dateOfBirth": "1990-01-02",
        },
    )

    contexts = require_status(
        "List current user's active tenant contexts",
        api.call("GET", "/api/v1/me/tenant-contexts?page=1&pageSize=50", tokens["shared"]),
        200,
    )
    items = contexts.get("items", [])
    if contexts.get("totalCount") != 2 or len(items) != 2:
        raise AssertionError(f"Expected two active persisted tenant contexts, received {contexts!r}")
    context_a = next((item for item in items if item.get("tenantId") == tenant_a), None)
    context_b = next((item for item in items if item.get("tenantId") == tenant_b), None)
    if context_a is None or context_b is None:
        raise AssertionError("The two persisted tenant memberships were not both returned.")
    if context_a.get("role") != "HospitalAdmin" or context_b.get("role") != "FacilityViewer":
        raise AssertionError("The same identity did not receive its tenant-specific persisted roles.")
    if "facility.delete" not in context_a.get("permissions", []):
        raise AssertionError("HospitalAdmin permissions were not derived from persisted membership.")
    if "facility.write" in context_b.get("permissions", []) or "facility.delete" in context_b.get("permissions", []):
        raise AssertionError("External or cross-tenant claims escalated the FacilityViewer permissions.")

    # Validate every persisted tenant role using tokens issued by the real
    # Keycloak server. The API must derive the exact expected grants from the
    # persisted membership; token claims are not an authorization source.
    expected_role_permissions = {
        "TenantAdmin": {"facility.read", "facility.write", "membership.manage", "membership.role.assign.nonclinical-system"},
        "HospitalAdmin": {"facility.read", "facility.write", "facility.delete", "patient.read", "patient.register", "appointment.manage", "audit.read"},
        "FacilityManager": {"facility.read", "facility.write"},
        "FacilityViewer": {"facility.read"},
        "PatientRegistrar": {"facility.read", "patient.read", "patient.register", "patient.identifier.read", "appointment.manage", "queue.manage", "billing.invoice.manage", "billing.payment.manage"},
        "ClinicalUser": {"facility.read", "patient.identity.read", "queue.read", "encounter.read", "encounter.manage", "encounter.sign", "encounter.amend"},
    }
    role_tokens = {
        "TenantAdmin": tokens["tenant-a-admin"],
        "HospitalAdmin": tokens["shared"],
        "FacilityViewer": tokens["facility-viewer"],
        "FacilityManager": tokens["facility-manager"],
        "PatientRegistrar": tokens["patient-registrar"],
        "ClinicalUser": tokens["clinical-user"],
    }

    # IPD permissions are intentionally not granted to any current tenant role
    # until the hospital-approved six-role matrix is accepted. Verify all six
    # persisted tenant roles and the PlatformOperator identity using real
    # Keycloak-issued tokens. The platform identity also has a separately
    # provisioned FacilityViewer membership in Tenant A; this grants no IPD or
    # clinical access and does not create membership in Tenant B.
    zero_id = "00000000-0000-0000-0000-000000000000"
    ipd_routes = (
        ("GET", f"/api/v1/hospitals/{hospital_a}/ipd/admissions?page=1&pageSize=25", None),
        ("GET", f"/api/v1/hospitals/{hospital_a}/ipd/beds", None),
        ("GET", f"/api/v1/hospitals/{hospital_a}/ipd/admissions/{zero_id}", None),
        ("POST", f"/api/v1/hospitals/{hospital_a}/ipd/admissions", {"patientId": zero_id}),
        (
            "POST",
            f"/api/v1/hospitals/{hospital_a}/ipd/admissions/{zero_id}/bed-placement",
            {"departmentId": zero_id, "wardId": zero_id, "roomId": zero_id, "bedId": zero_id},
        ),
        (
            "POST",
            f"/api/v1/hospitals/{hospital_a}/ipd/admissions/{zero_id}/bed-transfer",
            {
                "destination": {
                    "departmentId": zero_id,
                    "wardId": zero_id,
                    "roomId": zero_id,
                    "bedId": zero_id,
                },
                "reason": "CI permission boundary verification",
            },
        ),
    )
    ipd_role_tokens = {**role_tokens, "PlatformOperator": tokens["platform"]}
    for role, role_token in ipd_role_tokens.items():
        for method, route, payload in ipd_routes:
            expect_api_status(
                f"{role} is denied IPD {method} {route.split('/ipd/', 1)[-1].split('/')[0]}",
                api,
                method,
                route,
                role_token,
                tenant_a,
                403,
                payload,
            )

    for role, role_token in role_tokens.items():
        role_contexts = require_status(
            f"Read persisted {role} tenant context",
            api.call("GET", "/api/v1/me/tenant-contexts?page=1&pageSize=50", role_token),
            200,
        )
        role_items = role_contexts.get("items", [])
        context = next((item for item in role_items if item.get("tenantId") == tenant_a), None)
        if context is None or context.get("role") != role:
            raise AssertionError(f"Expected persisted {role} context for tenant A; received {role_contexts!r}")
        permissions = set(context.get("permissions", []))
        # None of the five baseline roles may receive IPD access before the
        # hospital-approved role/scope matrix is accepted. Verify the
        # effective context as well as the HTTP 403 route checks above.
        ipd_permissions = {
            "inpatient.read",
            "inpatient.admit",
            "inpatient.bed.assign",
            "inpatient.bed.transfer",
            "inpatient.admission.cancel",
            "inpatient.admission.discharge",
        }
        unexpected_ipd = ipd_permissions & permissions
        if unexpected_ipd:
            raise AssertionError(
                f"{role} unexpectedly received IPD permissions: {sorted(unexpected_ipd)!r}"
            )
        # Context permissions include explicitly assigned custom roles
        # created above; expected baseline capabilities must still be present.
        missing = expected_role_permissions[role] - permissions
        if missing:
            raise AssertionError(f"{role} is missing expected persisted permissions: {sorted(missing)!r}")
        if role != "HospitalAdmin" and "facility.delete" in permissions:
            raise AssertionError(f"{role} unexpectedly received facility.delete.")
        expect_api_status(
            f"{role} can read the tenant-scoped hospital collection",
            api, "GET", "/api/v1/hospitals", role_token, tenant_a, 200
        )

    # The FacilityManager may maintain facilities but must not read patient
    # records; PatientRegistrar may read patients; ClinicalUser receives only
    # patient identity access for encounter workflows, not general search.
    expect_api_status(
        "FacilityManager cannot search patient records", api, "GET",
        f"/api/v1/hospitals/{hospital_a}/patients?page=1&pageSize=25",
        tokens["facility-manager"], tenant_a, 403
    )
    expect_api_status(
        "PatientRegistrar can search patient records", api, "GET",
        f"/api/v1/hospitals/{hospital_a}/patients?page=1&pageSize=25",
        tokens["patient-registrar"], tenant_a, 200
    )
    expect_api_status(
        "TenantAdmin cannot search patient records", api, "GET",
        f"/api/v1/hospitals/{hospital_a}/patients?page=1&pageSize=25",
        tokens["tenant-a-admin"], tenant_a, 403
    )
    expect_api_status(
        "ClinicalUser cannot search patient records", api, "GET",
        f"/api/v1/hospitals/{hospital_a}/patients?page=1&pageSize=25",
        tokens["clinical-user"], tenant_a, 403
    )

    # Exercise duplicate-candidate review with real Keycloak tokens and a
    # synthetic patient. This verifies the persisted tenant role is evaluated
    # by the API, not merely reflected in a UI permission fixture.
    duplicate_family_name = f"Duplicate-{suffix}"
    duplicate_patient = require_status(
        "Register synthetic patient for duplicate-review acceptance",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/patients",
            tokens["patient-registrar"],
            tenant_a,
            {
                "givenName": "HeapCare",
                "middleName": "Scope",
                "familyName": duplicate_family_name,
                "dateOfBirth": "1990-01-02",
            },
        ),
        201,
    )
    duplicate_patient_id = duplicate_patient.get("id")
    if not duplicate_patient_id:
        raise AssertionError("Synthetic patient registration returned no patient ID.")

    duplicate_review_payload = {
        "givenName": "HeapCare",
        "middleName": "Scope",
        "familyName": duplicate_family_name,
        "dateOfBirth": "1990-01-02",
    }
    duplicate_review_path = f"/api/v1/hospitals/{hospital_a}/patients/duplicate-candidates"
    for role, role_token in (
        ("HospitalAdmin", tokens["shared"]),
        ("PatientRegistrar", tokens["patient-registrar"]),
    ):
        result = require_status(
            f"{role} can review duplicate candidates",
            api.call("POST", duplicate_review_path, role_token, tenant_a, duplicate_review_payload),
            200,
        )
        candidates = result.get("candidates", [])
        if result.get("evaluated") is not True or not any(
            candidate.get("patientId") == duplicate_patient_id for candidate in candidates
        ):
            raise AssertionError(f"{role} did not receive the expected hospital-local duplicate candidate.")

    denied_duplicate_reviews = (
        ("FacilityManager", tokens["facility-manager"], tenant_a, hospital_a),
        ("ClinicalUser", tokens["clinical-user"], tenant_a, hospital_a),
        ("FacilityViewer", tokens["shared"], tenant_b, hospital_b),
    )
    for role, role_token, tenant_id, hospital_id in denied_duplicate_reviews:
        status, body, _ = api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_id}/patients/duplicate-candidates",
            role_token,
            tenant_id,
            duplicate_review_payload,
        )
        if status != 403:
            raise AssertionError(
                f"{role} duplicate review must be forbidden; received HTTP {status}; response={body!r}"
            )
        serialized_body = json.dumps(body)
        if "HeapCare" in serialized_body or duplicate_family_name in serialized_body:
            raise AssertionError(f"{role} duplicate-review denial disclosed submitted patient names.")

    # Reuse the synthetic patient to create an in-progress walk-in.
    # The real ClinicalUser browser journey opens this queue item and retrieves
    # patient identity through the department-scoped clinical API.
    walk_in = require_status(
        "Register synthetic patient as an OPD walk-in",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/queue/walk-ins",
            tokens["patient-registrar"],
            tenant_a,
            {
                "departmentId": department_a,
                "patientId": duplicate_patient_id,
                "timeZoneId": "Asia/Kolkata",
            },
        ),
        201,
    )
    queue_entry_id = walk_in.get("id")
    if not queue_entry_id:
        raise AssertionError("Synthetic walk-in registration returned no queue entry ID.")

    require_status(
        "Call synthetic OPD queue token",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/queue/{queue_entry_id}/call",
            tokens["patient-registrar"],
            tenant_a,
            {"reason": None},
        ),
        200,
    )
    in_progress_queue_entry = require_status(
        "Start synthetic OPD consultation",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/queue/{queue_entry_id}/start",
            tokens["patient-registrar"],
            tenant_a,
            {"reason": None},
        ),
        200,
    )
    if in_progress_queue_entry.get("status") != "InProgress":
        raise AssertionError("Synthetic OPD walk-in did not reach the InProgress state.")

    queue_date = in_progress_queue_entry.get("queueDateLocal")
    if not queue_date:
        raise AssertionError("Synthetic OPD queue entry did not return its hospital-local service date.")
    department_queue_path = (
        f"/api/v1/hospitals/{hospital_a}/queue"
        f"?departmentId={department_a}&date={queue_date}&page=1&pageSize=50"
    )

    registrar_queue = require_status(
        "PatientRegistrar can read the assigned hospital department queue",
        api.call("GET", department_queue_path, tokens["patient-registrar"], tenant_a),
        200,
    )
    registrar_queue_items = registrar_queue.get("items", [])
    if not any(
        item.get("id") == queue_entry_id and item.get("status") == "InProgress"
        for item in registrar_queue_items
    ):
        raise AssertionError("PatientRegistrar did not receive the synthetic in-progress queue entry.")

    clinical_queue = require_status(
        "ClinicalUser can read the assigned hospital department queue",
        api.call("GET", department_queue_path, tokens["clinical-user"], tenant_a),
        200,
    )
    clinical_queue_items = clinical_queue.get("items", [])
    if not any(
        item.get("id") == queue_entry_id and item.get("status") == "InProgress"
        for item in clinical_queue_items
    ):
        raise AssertionError("ClinicalUser did not receive the synthetic in-progress queue entry.")

    expect_api_status(
        "FacilityManager cannot read the OPD department queue",
        api,
        "GET",
        department_queue_path,
        tokens["facility-manager"],
        tenant_a,
        403,
    )

    # Exercise the ClinicalUser encounter lifecycle using a second,
    # isolated synthetic patient/queue entry. Keep the original in-progress
    # encounter untouched for the browser's empty-note/sign-disabled check.
    clinical_patient_family_name = f"Clinical-{suffix.upper()}"
    clinical_patient_payload = {
        "givenName": "CI",
        "middleName": "Synthetic",
        "familyName": clinical_patient_family_name,
        "dateOfBirth": "1991-05-14",
    }
    clinical_duplicate_review = require_status(
        "PatientRegistrar completes duplicate review for the synthetic clinical patient",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/patients/duplicate-candidates",
            tokens["patient-registrar"],
            tenant_a,
            clinical_patient_payload,
        ),
        200,
    )
    if clinical_duplicate_review.get("evaluated") is not True or clinical_duplicate_review.get("candidates"):
        raise AssertionError("Synthetic clinical patient must pass an explicit no-match duplicate review.")

    clinical_patient = require_status(
        "PatientRegistrar registers the separate synthetic clinical patient",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/patients",
            tokens["patient-registrar"],
            tenant_a,
            clinical_patient_payload,
        ),
        201,
    )
    clinical_patient_id = clinical_patient.get("id")
    if not clinical_patient_id:
        raise AssertionError("Synthetic clinical patient registration returned no ID.")

    clinical_walk_in = require_status(
        "PatientRegistrar creates a separate synthetic clinical walk-in",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/queue/walk-ins",
            tokens["patient-registrar"],
            tenant_a,
            {
                "departmentId": department_a,
                "patientId": clinical_patient_id,
                "timeZoneId": "Asia/Kolkata",
            },
        ),
        201,
    )
    clinical_queue_entry_id = clinical_walk_in.get("id")
    if not clinical_queue_entry_id:
        raise AssertionError("Synthetic clinical walk-in returned no queue-entry ID.")

    require_status(
        "PatientRegistrar calls the separate synthetic clinical queue entry",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/queue/{clinical_queue_entry_id}/call",
            tokens["patient-registrar"],
            tenant_a,
            {"reason": None},
        ),
        200,
    )
    started_clinical_queue = require_status(
        "PatientRegistrar starts the separate synthetic clinical queue entry",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/queue/{clinical_queue_entry_id}/start",
            tokens["patient-registrar"],
            tenant_a,
            {"reason": None},
        ),
        200,
    )
    if started_clinical_queue.get("status") != "InProgress":
        raise AssertionError("Separate synthetic clinical queue entry did not reach InProgress.")

    clinical_encounter = require_status(
        "ClinicalUser creates an encounter from the in-progress synthetic queue entry",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/opd/queue/{clinical_queue_entry_id}/encounter",
            tokens["clinical-user"],
            tenant_a,
        ),
        201,
    )
    clinical_encounter_id = clinical_encounter.get("id")
    if (
        not clinical_encounter_id
        or clinical_encounter.get("status") != "InProgress"
        or clinical_encounter.get("createdBySubject") != subjects["clinical-user"]
        or clinical_encounter.get("patientId") != clinical_patient_id
    ):
        raise AssertionError("Clinical encounter creation did not preserve its patient, lifecycle or author attribution.")

    duplicate_clinical_encounter_status, _, _ = api.call(
        "POST",
        f"/api/v1/hospitals/{hospital_a}/opd/queue/{clinical_queue_entry_id}/encounter",
        tokens["clinical-user"],
        tenant_a,
    )
    if duplicate_clinical_encounter_status != 409:
        raise AssertionError(
            f"Duplicate encounter creation must return HTTP 409; received HTTP {duplicate_clinical_encounter_status}."
        )

    # Explicit CI placeholders only: no real history, examination, diagnosis
    # or treatment instruction is created in this ephemeral database.
    synthetic_note = {
        "chiefComplaint": "CI synthetic encounter fixture",
        "history": "Automated acceptance placeholder; no real patient history.",
        "examination": "Automated acceptance placeholder; no clinical findings recorded.",
        "assessment": "Synthetic CI assessment placeholder only.",
        "plan": "Synthetic CI plan placeholder only; not a care instruction.",
    }
    encounter_path = f"/api/v1/hospitals/{hospital_a}/opd/encounters/{clinical_encounter_id}"
    drafted_encounter = require_status(
        "ClinicalUser saves a synthetic OPD note draft",
        api.call(
            "PUT",
            encounter_path + "/note",
            tokens["clinical-user"],
            tenant_a,
            synthetic_note,
        ),
        200,
    )
    if drafted_encounter.get("assessment") != synthetic_note["assessment"]:
        raise AssertionError("Synthetic draft assessment was not returned after save.")

    signed_encounter = require_status(
        "Verified ClinicalUser signs the synthetic OPD encounter",
        api.call(
            "POST",
            encounter_path + "/sign",
            tokens["clinical-user"],
            tenant_a,
        ),
        200,
    )
    if (
        signed_encounter.get("status") != "Signed"
        or not signed_encounter.get("signedAtUtc")
        or signed_encounter.get("signedBySubject") != subjects["clinical-user"]
    ):
        raise AssertionError("The verified synthetic clinician did not receive correct OPD signer attribution.")

    closed_encounter = require_status(
        "Verified ClinicalUser closes the signed synthetic OPD encounter",
        api.call(
            "POST",
            encounter_path + "/close",
            tokens["clinical-user"],
            tenant_a,
        ),
        200,
    )
    if closed_encounter.get("status") != "Closed":
        raise AssertionError("The signed synthetic OPD encounter did not close.")

    amended_encounter = require_status(
        "Verified ClinicalUser adds an append-only synthetic amendment",
        api.call(
            "POST",
            encounter_path + "/amendments",
            tokens["clinical-user"],
            tenant_a,
            {
                "reason": "Synthetic CI amendment",
                "content": "Synthetic amendment fixture only; not a clinical instruction.",
            },
        ),
        200,
    )
    synthetic_amendments = amended_encounter.get("amendments", [])
    if not any(
        item.get("reason") == "Synthetic CI amendment"
        and item.get("content") == "Synthetic amendment fixture only; not a clinical instruction."
        and item.get("authorSubject") == subjects["clinical-user"]
        for item in synthetic_amendments
    ):
        raise AssertionError("The verified clinical amendment was not persisted with correct author attribution.")

    # Verify the read-only Patient Chart historical-note endpoint using the
    # same persisted real-Keycloak ClinicalUser identity. This route returns
    # clinical note content only after identity confirmation in the Web layer;
    # the service enforces both permissions and their same-assignment scope.
    historical_note_path = (
        f"/api/v1/hospitals/{hospital_a}/opd/patients/"
        f"{clinical_patient_id}/clinical-history/{clinical_encounter_id}"
    )
    historical_note_response = require_status(
        "ClinicalUser reads the prior signed/closed note through the Patient Chart endpoint",
        api.call("GET", historical_note_path, tokens["clinical-user"], tenant_a),
        200,
    )
    if (
        historical_note_response.get("id") != clinical_encounter_id
        or historical_note_response.get("hospitalId") != hospital_a
        or historical_note_response.get("departmentId") != department_a
        or historical_note_response.get("status") != "Closed"
        or historical_note_response.get("chiefComplaint") != synthetic_note["chiefComplaint"]
        or historical_note_response.get("assessment") != synthetic_note["assessment"]
        or not any(
            item.get("reason") == "Synthetic CI amendment"
            and item.get("content") == "Synthetic amendment fixture only; not a clinical instruction."
            for item in historical_note_response.get("amendments", [])
        )
    ):
        raise AssertionError("The historical Patient Chart note did not return the expected signed/closed synthetic content.")
    forbidden_history_fields = {
        "patientId",
        "queueEntryId",
        "createdByIssuer",
        "createdBySubject",
        "signedByIssuer",
        "signedBySubject",
    }
    present_history_fields = forbidden_history_fields.intersection(historical_note_response)
    if present_history_fields:
        raise AssertionError(
            f"The historical Patient Chart response exposed forbidden identity keys: {sorted(present_history_fields)!r}"
        )
    if any(
        {"authorIssuer", "authorSubject"}.intersection(amendment)
        for amendment in historical_note_response.get("amendments", [])
    ):
        raise AssertionError("The historical Patient Chart amendment exposed author identity keys.")

    # The historical reader accepts only terminal encounters. The same patient
    # must have a second, active encounter so the browser can open the prior
    # encounter from the timeline instead of mistaking it for the current note.
    require_status(
        "PatientRegistrar completes the first synthetic clinical queue entry before a second same-patient visit",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/queue/{clinical_queue_entry_id}/complete",
            tokens["patient-registrar"],
            tenant_a,
            {"reason": None},
        ),
        200,
    )
    clinical_history_walk_in = require_status(
        "PatientRegistrar creates a second synthetic same-patient OPD walk-in",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/queue/walk-ins",
            tokens["patient-registrar"],
            tenant_a,
            {
                "departmentId": department_a,
                "patientId": clinical_patient_id,
                "timeZoneId": "Asia/Kolkata",
            },
        ),
        201,
    )
    clinical_history_queue_entry_id = clinical_history_walk_in.get("id")
    if not clinical_history_queue_entry_id:
        raise AssertionError("The second same-patient synthetic walk-in returned no queue-entry ID.")
    require_status(
        "PatientRegistrar calls the second same-patient clinical queue entry",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/queue/{clinical_history_queue_entry_id}/call",
            tokens["patient-registrar"],
            tenant_a,
            {"reason": None},
        ),
        200,
    )
    clinical_history_queue = require_status(
        "PatientRegistrar starts the second same-patient clinical queue entry",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/queue/{clinical_history_queue_entry_id}/start",
            tokens["patient-registrar"],
            tenant_a,
            {"reason": None},
        ),
        200,
    )
    clinical_history_queue_token_number = clinical_history_queue.get("tokenNumber")
    clinical_history_queue_date_local = clinical_history_queue.get("queueDateLocal")
    if (
        clinical_history_queue.get("status") != "InProgress"
        or not clinical_history_queue_token_number
        or not clinical_history_queue_date_local
    ):
        raise AssertionError("The second same-patient clinical queue entry is missing its active token or service date.")
    clinical_history_encounter = require_status(
        "ClinicalUser creates the current encounter for the second same-patient visit",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/opd/queue/{clinical_history_queue_entry_id}/encounter",
            tokens["clinical-user"],
            tenant_a,
        ),
        201,
    )
    clinical_history_encounter_id = clinical_history_encounter.get("id")
    if (
        not clinical_history_encounter_id
        or clinical_history_encounter.get("status") != "InProgress"
        or clinical_history_encounter.get("patientId") != clinical_patient_id
        or clinical_history_encounter.get("createdBySubject") != subjects["clinical-user"]
    ):
        raise AssertionError("The second same-patient visit did not create the expected current OPD encounter.")
    in_progress_history_note_status, _, _ = api.call(
        "GET",
        (
            f"/api/v1/hospitals/{hospital_a}/opd/patients/"
            f"{clinical_patient_id}/clinical-history/{clinical_history_encounter_id}"
        ),
        tokens["clinical-user"],
        tenant_a,
    )
    if in_progress_history_note_status != 404:
        raise AssertionError(
            f"The historical note endpoint must hide an InProgress encounter; received HTTP {in_progress_history_note_status}."
        )

    # Exercise signed-OPD -> admission request -> independent hospital approval
    # through real Keycloak identities and the isolated PostgreSQL database.
    ipd_path = f"/api/v1/hospitals/{hospital_a}/ipd"
    admission_request = require_status(
        "Verified ClinicalUser submits an IPD request from its own signed OPD encounter",
        api.call(
            "POST",
            ipd_path + "/admission-requests",
            tokens["clinical-user"],
            tenant_a,
            {
                "encounterId": clinical_encounter_id,
                "reason": "Synthetic CI admission recommendation; not a real clinical decision.",
                "requestedDepartmentId": department_a,
            },
        ),
        201,
    )
    admission_request_id = admission_request.get("id")
    if (
        not admission_request_id
        or admission_request.get("status") != "Pending"
        or admission_request.get("hospitalId") != hospital_a
        or admission_request.get("patientId") != clinical_patient_id
        or admission_request.get("encounterId") != clinical_encounter_id
        or admission_request.get("sourceDepartmentId") != department_a
        or admission_request.get("requestedByIssuer") != issuer
        or admission_request.get("requestedBySubject") != subjects["clinical-user"]
        or admission_request.get("admissionId") is not None
    ):
        raise AssertionError(
            f"IPD admission request did not preserve its encounter, patient and requester attribution: {admission_request!r}"
        )

    duplicate_request = api.call(
        "POST",
        ipd_path + "/admission-requests",
        tokens["clinical-user"],
        tenant_a,
        {
            "encounterId": clinical_encounter_id,
            "reason": "Duplicate synthetic CI admission recommendation.",
            "requestedDepartmentId": department_a,
        },
    )
    require_status(
        "A second pending admission request for the same OPD encounter is rejected",
        duplicate_request,
        409,
    )

    requester_requests = require_status(
        "The requesting doctor can read its own pending admission request",
        api.call(
            "GET",
            ipd_path + "/admission-requests?page=1&pageSize=25&status=Pending",
            tokens["clinical-user"],
            tenant_a,
        ),
        200,
    )
    if requester_requests.get("totalCount") != 1 or not any(
        item.get("id") == admission_request_id for item in requester_requests.get("items", [])
    ):
        raise AssertionError("The requesting clinician could not retrieve its own pending request.")

    coordinator_requests = require_status(
        "The separate hospital coordinator can list pending admission requests",
        api.call(
            "GET",
            ipd_path + "/admission-requests?page=1&pageSize=25&status=Pending",
            tokens["ipd-coordinator"],
            tenant_a,
        ),
        200,
    )
    if coordinator_requests.get("totalCount") != 1 or not any(
        item.get("id") == admission_request_id for item in coordinator_requests.get("items", [])
    ):
        raise AssertionError("The hospital-scoped coordinator could not see the pending admission request.")

    coordinator_detail = require_status(
        "The hospital coordinator can read the admission request detail",
        api.call(
            "GET",
            ipd_path + f"/admission-requests/{admission_request_id}",
            tokens["ipd-coordinator"],
            tenant_a,
        ),
        200,
    )
    if coordinator_detail.get("status") != "Pending":
        raise AssertionError("The coordinator read an unexpected admission-request status.")

    expect_api_status(
        "The requesting doctor cannot approve its own IPD admission request",
        api,
        "POST",
        ipd_path + f"/admission-requests/{admission_request_id}/approve",
        tokens["clinical-user"],
        tenant_a,
        403,
        {"reason": "Self-approval must be denied."},
    )
    expect_api_status(
        "An admission coordinator without the request grant cannot submit an IPD request",
        api,
        "POST",
        ipd_path + "/admission-requests",
        tokens["ipd-coordinator"],
        tenant_a,
        403,
        {
            "encounterId": clinical_encounter_id,
            "reason": "Coordinator role must not inherit doctor request permission.",
            "requestedDepartmentId": department_a,
        },
    )
    expect_api_status(
        "The hospital coordinator cannot create an IPD episode or bypass the approval workflow",
        api,
        "POST",
        ipd_path + "/admissions",
        tokens["ipd-coordinator"],
        tenant_a,
        403,
        {"patientId": clinical_patient_id},
    )
    expect_api_status(
        "The requesting clinician cannot directly read inpatient admissions",
        api,
        "GET",
        ipd_path + "/admissions?page=1&pageSize=25",
        tokens["clinical-user"],
        tenant_a,
        403,
    )
    expect_api_status(
        "The requesting clinician cannot directly create an inpatient admission",
        api,
        "POST",
        ipd_path + "/admissions",
        tokens["clinical-user"],
        tenant_a,
        403,
        {"patientId": clinical_patient_id},
    )

    approval_reason = "Synthetic CI coordinator approval after independent review."
    approved_request = require_status(
        "A separate hospital-scoped coordinator approves the pending admission request",
        api.call(
            "POST",
            ipd_path + f"/admission-requests/{admission_request_id}/approve",
            tokens["ipd-coordinator"],
            tenant_a,
            {"reason": approval_reason},
        ),
        200,
    )
    admission_id = approved_request.get("admissionId")
    if (
        approved_request.get("status") != "Approved"
        or not admission_id
        or approved_request.get("approvedByIssuer") != issuer
        or approved_request.get("approvedBySubject") != subjects["ipd-coordinator"]
        or approved_request.get("approvalReason") != approval_reason
        or not approved_request.get("approvedAtUtc")
    ):
        raise AssertionError(
            f"Admission approval did not preserve independent coordinator attribution: {approved_request!r}"
        )

    replayed_approval = require_status(
        "Repeating approval returns the same linked inpatient episode",
        api.call(
            "POST",
            ipd_path + f"/admission-requests/{admission_request_id}/approve",
            tokens["ipd-coordinator"],
            tenant_a,
            {"reason": "Replay must not create a second inpatient episode."},
        ),
        200,
    )
    if replayed_approval.get("admissionId") != admission_id:
        raise AssertionError("Idempotent approval returned a different inpatient admission identifier.")

    requester_approved_detail = require_status(
        "The requester can read the approved result and linked inpatient episode",
        api.call(
            "GET",
            ipd_path + f"/admission-requests/{admission_request_id}",
            tokens["clinical-user"],
            tenant_a,
        ),
        200,
    )
    if (
        requester_approved_detail.get("status") != "Approved"
        or requester_approved_detail.get("admissionId") != admission_id
    ):
        raise AssertionError("The requester could not read the final approval state and linked admission.")

    # Read-only database assertions confirm exactly one linked episode and
    # immutable request/decision audit evidence, with no automatic bed assignment.
    ipd_sql = f"""
SELECT json_build_object(
    'admissionCount', (
        SELECT count(*)
        FROM inpatient_admissions
        WHERE "SourceAdmissionRequestId" = {_sql_literal(admission_request_id)}::uuid
    ),
    'bedPlacementCount', (
        SELECT count(*)
        FROM inpatient_bed_placements
        WHERE "AdmissionId" IN (
            SELECT "Id" FROM inpatient_admissions
            WHERE "SourceAdmissionRequestId" = {_sql_literal(admission_request_id)}::uuid
        )
    ),
    'requestSubmittedAuditCount', (
        SELECT count(*) FROM inpatient_admission_request_audits
        WHERE "AdmissionRequestId" = {_sql_literal(admission_request_id)}::uuid
          AND "EventType" = 'RequestSubmitted'
          AND "ActorSubject" = {_sql_literal(subjects["clinical-user"])}
    ),
    'requestApprovedAuditCount', (
        SELECT count(*) FROM inpatient_admission_request_audits
        WHERE "AdmissionRequestId" = {_sql_literal(admission_request_id)}::uuid
          AND "EventType" = 'RequestApproved'
          AND "ActorSubject" = {_sql_literal(subjects["ipd-coordinator"])}
    ),
    'admissionCreatedAuditCount', (
        SELECT count(*) FROM inpatient_admission_request_audits
        WHERE "AdmissionRequestId" = {_sql_literal(admission_request_id)}::uuid
          AND "EventType" = 'AdmissionCreated'
          AND "ActorSubject" = {_sql_literal(subjects["ipd-coordinator"])}
    )
)::text;
"""
    ipd_sql_result = subprocess.run(
        [
            "docker", "compose",
            "--project-name", "heapcare-fullstack-ci",
            "--env-file", str(ENV_FILE),
            "-f", str(LOCAL_ROOT / "docker-compose.yml"),
            "-f", str(LOCAL_ROOT / "docker-compose.observability.yml"),
            "exec", "-T", "postgres",
            "psql", "-U", "compilecare", "-d", "compilecare",
            "-v", "ON_ERROR_STOP=1", "-At", "-c", ipd_sql,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if ipd_sql_result.returncode != 0:
        safe_error = (ipd_sql_result.stderr or ipd_sql_result.stdout or "no database output")[-2000:]
        raise RuntimeError(f"Could not verify synthetic IPD admission persistence: {safe_error}")
    try:
        ipd_summary = json.loads(ipd_sql_result.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as error:
        raise RuntimeError("PostgreSQL returned an invalid IPD admission acceptance summary.") from error
    expected_ipd_summary = {
        "admissionCount": 1,
        "bedPlacementCount": 0,
        "requestSubmittedAuditCount": 1,
        "requestApprovedAuditCount": 1,
        "admissionCreatedAuditCount": 1,
    }
    if ipd_summary != expected_ipd_summary:
        raise AssertionError(f"IPD admission persistence/audit/bed-placement boundary failed: {ipd_summary!r}")

    print(
        "Verified real-Keycloak IPD workflow: department-scoped verified clinician request, "
        "separate hospital-scoped coordinator approval, self-approval and bypass denials, "
        "idempotent single episode creation, attributed domain audits and zero bed placements."
    )

    # A separate real Keycloak ClinicalUser has only generic role permissions.
    # It has no StaffIdentityLink, verified credential or clinical privilege.
    unverified_patient_family_name = f"Unverified-{suffix.upper()}"
    unverified_patient_payload = {
        "givenName": "CI",
        "middleName": "Unverified",
        "familyName": unverified_patient_family_name,
        "dateOfBirth": "1992-06-15",
    }
    unverified_duplicate_review = require_status(
        "PatientRegistrar reviews the separate unverified-clinician patient identity",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/patients/duplicate-candidates",
            tokens["patient-registrar"],
            tenant_a,
            unverified_patient_payload,
        ),
        200,
    )
    if unverified_duplicate_review.get("evaluated") is not True or unverified_duplicate_review.get("candidates"):
        raise AssertionError("Unverified-clinician synthetic patient must pass an explicit no-match duplicate review.")

    unverified_patient = require_status(
        "PatientRegistrar registers a separate patient for unverified ClinicalUser denial",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/patients",
            tokens["patient-registrar"],
            tenant_a,
            unverified_patient_payload,
        ),
        201,
    )
    unverified_patient_id = unverified_patient.get("id")
    if not unverified_patient_id:
        raise AssertionError("Unverified-clinician synthetic patient registration returned no ID.")

    unverified_walk_in = require_status(
        "PatientRegistrar creates a separate walk-in for unverified ClinicalUser denial",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/queue/walk-ins",
            tokens["patient-registrar"],
            tenant_a,
            {
                "departmentId": department_a,
                "patientId": unverified_patient_id,
                "timeZoneId": "Asia/Kolkata",
            },
        ),
        201,
    )
    unverified_queue_entry_id = unverified_walk_in.get("id")
    if not unverified_queue_entry_id:
        raise AssertionError("Unverified-clinician walk-in returned no queue entry ID.")

    require_status(
        "PatientRegistrar calls the unverified-clinician synthetic queue entry",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/queue/{unverified_queue_entry_id}/call",
            tokens["patient-registrar"],
            tenant_a,
            {"reason": None},
        ),
        200,
    )
    unverified_started_queue = require_status(
        "PatientRegistrar starts the unverified-clinician synthetic queue entry",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/queue/{unverified_queue_entry_id}/start",
            tokens["patient-registrar"],
            tenant_a,
            {"reason": None},
        ),
        200,
    )
    if unverified_started_queue.get("status") != "InProgress":
        raise AssertionError("Unverified-clinician synthetic queue did not reach InProgress.")

    unverified_encounter = require_status(
        "Unverified ClinicalUser can create a permitted unsigned OPD draft",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/opd/queue/{unverified_queue_entry_id}/encounter",
            tokens["clinical-unverified"],
            tenant_a,
        ),
        201,
    )
    unverified_encounter_id = unverified_encounter.get("id")
    if not unverified_encounter_id or unverified_encounter.get("status") != "InProgress":
        raise AssertionError("Unverified ClinicalUser did not receive an in-progress synthetic encounter.")
    unverified_encounter_path = f"/api/v1/hospitals/{hospital_a}/opd/encounters/{unverified_encounter_id}"

    unverified_draft = require_status(
        "Unverified ClinicalUser saves an unsigned synthetic OPD note draft",
        api.call(
            "PUT",
            unverified_encounter_path + "/note",
            tokens["clinical-unverified"],
            tenant_a,
            {
                "chiefComplaint": "CI unverified clinician draft",
                "history": "Automated authorization placeholder only.",
                "examination": "No clinical findings recorded in this authorization test.",
                "assessment": "Unverified clinician assessment placeholder.",
                "plan": "No care instruction; this fixture tests authorization only.",
            },
        ),
        200,
    )
    if not unverified_draft.get("assessment"):
        raise AssertionError("Unverified ClinicalUser draft content was not persisted.")

    sign_status, _, sign_body = api.call(
        "POST",
        unverified_encounter_path + "/sign",
        tokens["clinical-unverified"],
        tenant_a,
    )
    if sign_status != 403:
        raise AssertionError(
            "ClinicalUser with no approved staff identity link, verified credential or active "
            f"clinical privilege must not sign an OPD encounter; received HTTP {sign_status}: {sign_body!r}"
        )

    amendment_status, _, amendment_body = api.call(
        "POST",
        unverified_encounter_path + "/amendments",
        tokens["clinical-unverified"],
        tenant_a,
        {
            "reason": "Synthetic unauthorized amendment attempt",
            "content": "This must remain denied without a verified clinical privilege.",
        },
    )
    if amendment_status != 403:
        raise AssertionError(
            "ClinicalUser without an approved OPD amendment privilege must be denied; "
            f"received HTTP {amendment_status}: {amendment_body!r}"
        )

    persisted_unverified_encounter = require_status(
        "Unverified ClinicalUser re-reads the encounter after denied sign and amendment",
        api.call(
            "GET",
            unverified_encounter_path,
            tokens["clinical-unverified"],
            tenant_a,
        ),
        200,
    )
    if (
        persisted_unverified_encounter.get("status") != "InProgress"
        or persisted_unverified_encounter.get("assessment") != unverified_draft.get("assessment")
        or persisted_unverified_encounter.get("signedAtUtc") is not None
        or persisted_unverified_encounter.get("signedBySubject") is not None
        or persisted_unverified_encounter.get("amendments", [])
    ):
        raise AssertionError(
            "Denied clinical signing/amendment must preserve the unverified encounter as unsigned without signer attribution or amendments."
        )

    expect_api_status(
        "PatientRegistrar cannot read the unverified ClinicalUser encounter",
        api,
        "GET",
        unverified_encounter_path,
        tokens["patient-registrar"],
        tenant_a,
        403,
    )

    print(
        "Verified a synthetic clinician with independent approved identity/credential/privileges can sign, close and amend an OPD encounter; "
        "a separate real Keycloak ClinicalUser without those records can save a draft but receives 403 for sign/amend and remains unsigned."
    )

    # Prescriptions may be drafted only against an InProgress or Signed OPD
    # encounter. Create a separate synthetic visit and leave it Signed (not
    # Closed) so this scenario exercises the actual API lifecycle invariant.
    prescription_patient_payload = {
        "givenName": "CI",
        "middleName": "Synthetic",
        "familyName": f"Prescription-{suffix.upper()}",
        "dateOfBirth": "1993-07-18",
    }
    prescription_patient_review = require_status(
        "PatientRegistrar reviews the separate synthetic prescription patient",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/patients/duplicate-candidates",
            tokens["patient-registrar"],
            tenant_a,
            prescription_patient_payload,
        ),
        200,
    )
    if prescription_patient_review.get("evaluated") is not True or prescription_patient_review.get("candidates"):
        raise AssertionError("Synthetic prescription patient did not pass duplicate review.")

    prescription_patient = require_status(
        "PatientRegistrar registers the separate synthetic prescription patient",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/patients",
            tokens["patient-registrar"],
            tenant_a,
            prescription_patient_payload,
        ),
        201,
    )
    prescription_patient_id = prescription_patient.get("id")
    if not prescription_patient_id:
        raise AssertionError("Synthetic prescription patient registration returned no ID.")

    prescription_walk_in = require_status(
        "PatientRegistrar creates an in-progress OPD visit for prescription acceptance",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/queue/walk-ins",
            tokens["patient-registrar"],
            tenant_a,
            {
                "departmentId": department_a,
                "patientId": prescription_patient_id,
                "timeZoneId": "Asia/Kolkata",
            },
        ),
        201,
    )
    prescription_queue_id = prescription_walk_in.get("id")
    if not prescription_queue_id:
        raise AssertionError("Synthetic prescription visit returned no queue entry ID.")

    require_status(
        "PatientRegistrar calls the prescription acceptance queue entry",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/queue/{prescription_queue_id}/call",
            tokens["patient-registrar"],
            tenant_a,
            {"reason": None},
        ),
        200,
    )
    require_status(
        "PatientRegistrar starts the prescription acceptance consultation",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/queue/{prescription_queue_id}/start",
            tokens["patient-registrar"],
            tenant_a,
            {"reason": None},
        ),
        200,
    )

    prescription_encounter = require_status(
        "Verified clinician creates the separate prescription OPD encounter",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/opd/queue/{prescription_queue_id}/encounter",
            tokens["clinical-user"],
            tenant_a,
        ),
        201,
    )
    prescription_encounter_id = prescription_encounter.get("id")
    if (
        not prescription_encounter_id
        or prescription_encounter.get("status") != "InProgress"
        or prescription_encounter.get("patientId") != prescription_patient_id
        or prescription_encounter.get("createdBySubject") != subjects["clinical-user"]
    ):
        raise AssertionError("Separate prescription encounter did not retain patient and clinician attribution.")

    prescription_encounter_path = f"/api/v1/hospitals/{hospital_a}/opd/encounters/{prescription_encounter_id}"
    require_status(
        "Verified clinician saves a synthetic prescription encounter note",
        api.call(
            "PUT",
            prescription_encounter_path + "/note",
            tokens["clinical-user"],
            tenant_a,
            {
                "chiefComplaint": "Synthetic prescription acceptance fixture",
                "history": "Synthetic CI placeholder only.",
                "examination": "No clinical findings; authorization fixture only.",
                "assessment": "Synthetic CI assessment placeholder.",
                "plan": "No care instruction; prescription API acceptance only.",
            },
        ),
        200,
    )
    prescription_signed_encounter = require_status(
        "Verified clinician signs the separate prescription encounter",
        api.call(
            "POST",
            prescription_encounter_path + "/sign",
            tokens["clinical-user"],
            tenant_a,
        ),
        200,
    )
    if prescription_signed_encounter.get("status") != "Signed":
        raise AssertionError("Prescription acceptance encounter must remain Signed and not Closed.")

    # Exercise the e-prescription workflow with real Keycloak-issued tokens,
    # hospital/department scoped API permissions and independent clinical
    # privileges. All medication catalogue values and prescription content are
    # synthetic placeholders and are not dosing or treatment recommendations.
    catalogue_code = f"CI-SYNTHETIC-MED-{suffix.upper()}"
    catalogue_item = require_status(
        "Hospital-scoped catalogue manager creates a synthetic medication catalogue item",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/medications/catalogue",
            tokens["facility-manager"],
            tenant_a,
            {
                "code": catalogue_code,
                "displayName": "Synthetic CI Medication",
                "genericName": "Synthetic CI Generic",
                "brandName": None,
                "dosageForm": "Test tablet",
                "strength": "Test strength",
                "defaultRoute": "Test route",
            },
        ),
        201,
    )
    catalogue_item_id = catalogue_item.get("id")
    if (
        not catalogue_item_id
        or catalogue_item.get("hospitalId") != hospital_a
        or catalogue_item.get("code") != catalogue_code
        or catalogue_item.get("isActive") is not True
    ):
        raise AssertionError(f"Synthetic medication catalogue creation returned an unexpected result: {catalogue_item!r}")

    catalogue_search = require_status(
        "Hospital-scoped catalogue manager can search the synthetic catalogue item",
        api.call(
            "GET",
            f"/api/v1/hospitals/{hospital_a}/medications/catalogue?search={catalogue_code}&page=1&pageSize=10",
            tokens["facility-manager"],
            tenant_a,
        ),
        200,
    )
    if catalogue_search.get("totalCount") != 1 or not any(
        item.get("id") == catalogue_item_id for item in catalogue_search.get("items", [])
    ):
        raise AssertionError("The synthetic medication catalogue item was not searchable in its hospital.")

    duplicate_catalogue_status, _, _ = api.call(
        "POST",
        f"/api/v1/hospitals/{hospital_a}/medications/catalogue",
        tokens["facility-manager"],
        tenant_a,
        {
            "code": catalogue_code,
            "displayName": "Duplicate Synthetic CI Medication",
            "genericName": "Duplicate Synthetic CI Generic",
            "brandName": None,
            "dosageForm": "Test tablet",
            "strength": "Test strength",
            "defaultRoute": "Test route",
        },
    )
    if duplicate_catalogue_status != 409:
        raise AssertionError(
            f"A duplicate hospital medication catalogue code must return HTTP 409; received {duplicate_catalogue_status}."
        )

    prescription_path = f"/api/v1/hospitals/{hospital_a}/opd/prescriptions"
    medication_line = {
        "medicationCatalogueItemId": catalogue_item_id,
        "dose": "Synthetic test dose",
        "route": "Test route",
        "frequency": "Synthetic test frequency",
        "durationDays": 3,
        "quantity": 3,
        "instructions": "CI placeholder only; not a care instruction.",
    }
    prescription_draft = require_status(
        "Verified clinician creates a draft linked to its signed OPD encounter",
        api.call(
            "POST",
            prescription_path,
            tokens["clinical-user"],
            tenant_a,
            {
                "encounterId": prescription_encounter_id,
                "reissueOfPrescriptionId": None,
                "items": [medication_line],
            },
        ),
        201,
    )
    prescription_id = prescription_draft.get("id")
    if (
        not prescription_id
        or prescription_draft.get("status") != "Draft"
        or prescription_draft.get("hospitalId") != hospital_a
        or prescription_draft.get("patientId") != prescription_patient_id
        or prescription_draft.get("encounterId") != prescription_encounter_id
        or prescription_draft.get("prescriberIssuer") != issuer
        or prescription_draft.get("prescriberSubject") != subjects["clinical-user"]
        or len(prescription_draft.get("items", [])) != 1
        or prescription_draft.get("pharmacyHandoffs")
    ):
        raise AssertionError(f"Prescription draft did not retain its scoped encounter and author attribution: {prescription_draft!r}")

    updated_prescription = require_status(
        "Original prescriber can update an unsigned prescription draft",
        api.call(
            "PUT",
            prescription_path + f"/{prescription_id}",
            tokens["clinical-user"],
            tenant_a,
            {
                "items": [{
                    **medication_line,
                    "dose": "Replacement synthetic dose",
                    "instructions": "Replacement synthetic CI placeholder.",
                }],
            },
        ),
        200,
    )
    if (
        updated_prescription.get("status") != "Draft"
        or len(updated_prescription.get("items", [])) != 1
        or updated_prescription["items"][0].get("dose") != "Replacement synthetic dose"
        or updated_prescription["items"][0].get("instructions") != "Replacement synthetic CI placeholder."
        or updated_prescription["items"][0].get("sortOrder", -1) <= prescription_draft["items"][0].get("sortOrder", -1)
    ):
        raise AssertionError("Prescription draft revision was not retained as a new immutable item revision.")

    signed_prescription = require_status(
        "Verified original OIDC prescriber signs the prescription",
        api.call(
            "POST",
            prescription_path + f"/{prescription_id}/sign",
            tokens["clinical-user"],
            tenant_a,
        ),
        200,
    )
    if (
        signed_prescription.get("status") != "Signed"
        or signed_prescription.get("signedByIssuer") != issuer
        or signed_prescription.get("signedBySubject") != subjects["clinical-user"]
        or not signed_prescription.get("signedAtUtc")
        or not any(
            handoff.get("eventType") == "PrescriptionSigned"
            and handoff.get("status") == "Pending"
            and not handoff.get("acknowledgedAtUtc")
            for handoff in signed_prescription.get("pharmacyHandoffs", [])
        )
    ):
        raise AssertionError(f"Prescription signing attribution or pending pharmacy hand-off was invalid: {signed_prescription!r}")

    expect_api_status(
        "Signed prescription draft is immutable",
        api,
        "PUT",
        prescription_path + f"/{prescription_id}",
        tokens["clinical-user"],
        tenant_a,
        409,
        {
            "items": [{
                **medication_line,
                "dose": "Attempted edit after signing",
                "instructions": "This valid payload must be rejected because the prescription is signed.",
            }],
        },
    )

    unauthenticated_read = api.call(
        "GET",
        prescription_path + f"/{prescription_id}",
        tokens["patient-registrar"],
        tenant_a,
    )
    if unauthenticated_read[0] != 403:
        raise AssertionError(
            f"PatientRegistrar without prescription.read must receive 403; received {unauthenticated_read[0]}."
        )

    cancelled_prescription = require_status(
        "Verified clinician cancels a signed prescription with a reason",
        api.call(
            "POST",
            prescription_path + f"/{prescription_id}/cancel",
            tokens["clinical-user"],
            tenant_a,
            {"reason": "Synthetic CI cancellation; not a clinical instruction."},
        ),
        200,
    )
    if (
        cancelled_prescription.get("status") != "Cancelled"
        or cancelled_prescription.get("cancelledByIssuer") != issuer
        or cancelled_prescription.get("cancelledBySubject") != subjects["clinical-user"]
        or cancelled_prescription.get("cancellationReason") != "Synthetic CI cancellation; not a clinical instruction."
        or not cancelled_prescription.get("cancelledAtUtc")
        or not any(
            handoff.get("eventType") == "PrescriptionCancelled"
            and handoff.get("status") == "Pending"
            and not handoff.get("acknowledgedAtUtc")
            for handoff in cancelled_prescription.get("pharmacyHandoffs", [])
        )
    ):
        raise AssertionError(f"Prescription cancellation attribution or pending hand-off was invalid: {cancelled_prescription!r}")

    replacement_prescription = require_status(
        "Original prescriber creates an explicitly linked replacement draft after cancellation",
        api.call(
            "POST",
            prescription_path,
            tokens["clinical-user"],
            tenant_a,
            {
                "encounterId": prescription_encounter_id,
                "reissueOfPrescriptionId": prescription_id,
                "items": [medication_line],
            },
        ),
        201,
    )
    replacement_id = replacement_prescription.get("id")
    if (
        not replacement_id
        or replacement_prescription.get("status") != "Draft"
        or replacement_prescription.get("reissueOfPrescriptionId") != prescription_id
    ):
        raise AssertionError(f"Replacement prescription did not reference the cancelled source: {replacement_prescription!r}")

    replacement_signed = require_status(
        "Verified prescriber signs the explicitly linked replacement prescription",
        api.call(
            "POST",
            prescription_path + f"/{replacement_id}/sign",
            tokens["clinical-user"],
            tenant_a,
        ),
        200,
    )
    if (
        replacement_signed.get("status") != "Signed"
        or not any(
            handoff.get("eventType") == "PrescriptionSigned"
            and handoff.get("status") == "Pending"
            for handoff in replacement_signed.get("pharmacyHandoffs", [])
        )
    ):
        raise AssertionError("The replacement prescription did not emit its own pending signing hand-off.")

    unverified_prescription_draft = require_status(
        "Unverified ClinicalUser can create only an unsigned prescription draft",
        api.call(
            "POST",
            prescription_path,
            tokens["clinical-unverified"],
            tenant_a,
            {
                "encounterId": prescription_encounter_id,
                "reissueOfPrescriptionId": None,
                "items": [medication_line],
            },
        ),
        201,
    )
    unverified_prescription_id = unverified_prescription_draft.get("id")
    if (
        not unverified_prescription_id
        or unverified_prescription_draft.get("status") != "Draft"
        or unverified_prescription_draft.get("prescriberStaffProfileId") is not None
        or unverified_prescription_draft.get("signedAtUtc") is not None
    ):
        raise AssertionError("Unverified ClinicalUser did not receive a persisted unsigned-only prescription draft.")

    unverified_sign_status, _, unverified_sign_body = api.call(
        "POST",
        prescription_path + f"/{unverified_prescription_id}/sign",
        tokens["clinical-unverified"],
        tenant_a,
    )
    if unverified_sign_status != 403:
        raise AssertionError(
            "A ClinicalUser with API sign permission but no active verified identity/credential/privilege "
            f"must not sign a prescription; received HTTP {unverified_sign_status}: {unverified_sign_body!r}"
        )

    unchanged_unverified_prescription = require_status(
        "Re-read the unverified prescription after denied signing",
        api.call(
            "GET",
            prescription_path + f"/{unverified_prescription_id}",
            tokens["clinical-unverified"],
            tenant_a,
        ),
        200,
    )
    if (
        unchanged_unverified_prescription.get("status") != "Draft"
        or unchanged_unverified_prescription.get("signedAtUtc") is not None
        or unchanged_unverified_prescription.get("signedBySubject") is not None
        or unchanged_unverified_prescription.get("pharmacyHandoffs")
    ):
        raise AssertionError("Denied prescription signing changed the unverified draft or emitted a hand-off.")

    prescription_list = require_status(
        "Read all prescriptions linked to the authorized OPD encounter",
        api.call(
            "GET",
            f"/api/v1/hospitals/{hospital_a}/opd/encounters/{prescription_encounter_id}/prescriptions",
            tokens["clinical-user"],
            tenant_a,
        ),
        200,
    )
    if not any(item.get("id") == prescription_id for item in prescription_list):
        raise AssertionError("The authorized OPD encounter prescription list omitted the signed/cancelled prescription.")

    # Confirm hand-off rows were recorded as pending in PostgreSQL. This is
    # an outbox hand-off boundary only: it does not acknowledge, dispense,
    # decrement stock or create a medication-administration record.
    sql = f"""
SELECT json_build_object(
    'signedHandoffCount', (
        SELECT count(*) FROM prescription_pharmacy_handoffs
        WHERE "PrescriptionId" = {_sql_literal(prescription_id)}::uuid
          AND "EventType" = 'PrescriptionSigned'
          AND "Status" = 'Pending'
          AND "AcknowledgedAtUtc" IS NULL
    ),
    'cancelledHandoffCount', (
        SELECT count(*) FROM prescription_pharmacy_handoffs
        WHERE "PrescriptionId" = {_sql_literal(prescription_id)}::uuid
          AND "EventType" = 'PrescriptionCancelled'
          AND "Status" = 'Pending'
          AND "AcknowledgedAtUtc" IS NULL
    ),
    'replacementSignedHandoffCount', (
        SELECT count(*) FROM prescription_pharmacy_handoffs
        WHERE "PrescriptionId" = {_sql_literal(replacement_id)}::uuid
          AND "EventType" = 'PrescriptionSigned'
          AND "Status" = 'Pending'
          AND "AcknowledgedAtUtc" IS NULL
    ),
    'unverifiedHandoffCount', (
        SELECT count(*) FROM prescription_pharmacy_handoffs
        WHERE "PrescriptionId" = {_sql_literal(unverified_prescription_id)}::uuid
    )
)::text;
"""
    sql_result = subprocess.run(
        [
            "docker", "compose",
            "--project-name", "heapcare-fullstack-ci",
            "--env-file", str(ENV_FILE),
            "-f", str(LOCAL_ROOT / "docker-compose.yml"),
            "-f", str(LOCAL_ROOT / "docker-compose.observability.yml"),
            "exec", "-T", "postgres",
            "psql", "-U", "compilecare", "-d", "compilecare",
            "-v", "ON_ERROR_STOP=1", "-At", "-c", sql,
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if sql_result.returncode != 0:
        safe_error = (sql_result.stderr or sql_result.stdout or "no database output")[-2000:]
        raise RuntimeError(f"Could not verify synthetic prescription hand-off persistence: {safe_error}")
    try:
        prescription_summary = json.loads(sql_result.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as error:
        raise RuntimeError("PostgreSQL returned an invalid prescription hand-off acceptance summary.") from error
    expected_prescription_summary = {
        "signedHandoffCount": 1,
        "cancelledHandoffCount": 1,
        "replacementSignedHandoffCount": 1,
        "unverifiedHandoffCount": 0,
    }
    if prescription_summary != expected_prescription_summary:
        raise AssertionError(
            f"Prescription hand-off persistence boundary failed: {prescription_summary!r}"
        )

    print(
        "Verified real-Keycloak OPD e-prescription: hospital-owned synthetic catalogue, "
        "department-scoped verified clinician draft/sign/cancel/reissue, pending idempotent pharmacy hand-offs, "
        "unverified draft-only denial, and no dispensing/stock/MAR side effects."
    )

    # Verify the OPD billing workflow with real Keycloak-issued HospitalAdmin
    # and PatientRegistrar identities. All visit, invoice and payment records
    # are synthetic and short-lived in this isolated acceptance database.
    service_code = f"CI-OPD-{suffix.upper()}"
    service_item = require_status(
        "HospitalAdmin can create a synthetic OPD billing service item",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/billing/service-items",
            tokens["shared"],
            tenant_a,
            {
                "code": service_code,
                "name": "CI OPD Consultation",
                "category": "Consultation",
                "unitPrice": 500.0,
                "isActive": True,
            },
        ),
        201,
    )
    service_item_id = service_item.get("id")
    if not service_item_id:
        raise AssertionError("Synthetic OPD billing service item returned no ID.")

    invoice_path = f"/api/v1/hospitals/{hospital_a}/billing/invoices"
    invoice = require_status(
        "PatientRegistrar can issue an invoice for the in-progress OPD visit",
        api.call(
            "POST",
            invoice_path,
            tokens["patient-registrar"],
            tenant_a,
            {
                "queueEntryId": queue_entry_id,
                "lines": [{"serviceItemId": service_item_id, "quantity": 1}],
            },
        ),
        201,
    )
    invoice_id = invoice.get("id")
    invoice_number = invoice.get("invoiceNumber")
    if not invoice_id or not invoice_number:
        raise AssertionError("Synthetic OPD invoice did not return its identity and invoice number.")
    if invoice.get("status") != "Issued" or invoice.get("subtotal") != 500.0:
        raise AssertionError(f"Synthetic OPD invoice has an unexpected initial state: {invoice!r}")

    patient_identity_path = (
        f"/api/v1/hospitals/{hospital_a}/billing/invoices/{invoice_id}/patient-identity"
    )
    expect_api_status(
        "HospitalAdmin baseline cannot read billing patient identity without the dedicated permission",
        api,
        "GET",
        patient_identity_path,
        tokens["shared"],
        tenant_a,
        403,
    )
    expect_api_status(
        "TenantAdmin cannot read billing patient identity",
        api,
        "GET",
        patient_identity_path,
        tokens["tenant-a-admin"],
        tenant_a,
        403,
    )
    expect_api_status(
        "PatientRegistrar baseline cannot read billing patient identity without invoice-read and dedicated identity grants",
        api,
        "GET",
        patient_identity_path,
        tokens["patient-registrar"],
        tenant_a,
        403,
    )

    # Configure the hospital's local MRN sequence and assign a synthetic MRN
    # to the existing CI patient. Patient registration does not implicitly
    # create identifiers; this uses the real HospitalAdmin MRN-policy API.
    mrn_policy = require_status(
        "HospitalAdmin configures the synthetic Hospital A MRN policy",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/patient-identifier-policy",
            tokens["shared"],
            tenant_a,
            {"prefix": f"CI{suffix.upper()}", "numberLength": 6},
        ),
        201,
    )
    if mrn_policy.get("hospitalId") != hospital_a:
        raise AssertionError(f"The synthetic MRN policy was not bound to Hospital A: {mrn_policy!r}")

    assigned_mrn = require_status(
        "HospitalAdmin assigns a Hospital A local MRN to the synthetic billing patient",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/patients/{duplicate_patient_id}/identifiers/mrn",
            tokens["shared"],
            tenant_a,
        ),
        200,
    )
    if (
        assigned_mrn.get("patientId") != duplicate_patient_id
        or assigned_mrn.get("hospitalId") != hospital_a
        or assigned_mrn.get("typeCode") != "MRN"
        or not assigned_mrn.get("value")
    ):
        raise AssertionError(f"The synthetic patient did not receive a Hospital A MRN: {assigned_mrn!r}")

    # Insert a minimal, synthetic authorization fixture directly into this
    # disposable CI database. This is intentionally not a production API,
    # role-delegation path or persisted production grant. The real Keycloak
    # PatientRegistrar token is used for all following authorization checks.
    role_code = f"ci-billing-id-{suffix.lower()}"
    seed_sql = f"""
WITH created_role AS (
    INSERT INTO tenant_roles
        ("Id", "TenantId", "Code", "Name", "Description", "IsSystem", "IsActive",
         "PermissionsRevision", "CreatedAtUtc", "UpdatedAtUtc", "Version")
    VALUES (
        gen_random_uuid(), {_sql_literal(tenant_a)}::uuid, {_sql_literal(role_code)},
        'CI Billing Identity Fixture',
        'Synthetic-only Department-scoped fixture for real-Keycloak acceptance.',
        FALSE, TRUE, 0, NOW(), NOW(), gen_random_uuid()
    )
    RETURNING "Id"
),
created_permissions AS (
    INSERT INTO tenant_role_permissions
        ("Id", "TenantId", "RoleId", "PermissionCode", "CreatedAtUtc", "UpdatedAtUtc", "Version")
    SELECT gen_random_uuid(), {_sql_literal(tenant_a)}::uuid, created_role."Id",
           permissions.permission_code, NOW(), NOW(), gen_random_uuid()
    FROM created_role
    CROSS JOIN (VALUES
        ('billing.invoice.read'),
        ('billing.patient.identity.read')
    ) AS permissions(permission_code)
    RETURNING "RoleId"
),
created_assignment AS (
    INSERT INTO membership_role_assignments
        ("Id", "TenantId", "MembershipId", "RoleId", "Status",
         "EffectiveFromUtc", "EffectiveUntilUtc", "AssignedByIssuer", "AssignedBySubject",
         "Reason", "CreatedAtUtc", "UpdatedAtUtc", "Version")
    SELECT gen_random_uuid(), {_sql_literal(tenant_a)}::uuid,
           {_sql_literal(role_memberships['PatientRegistrar'])}::uuid,
           created_role."Id", 'Active', NOW() - INTERVAL '1 minute', NULL,
           NULL, NULL,
           'Synthetic-only Local CI fixture; not a production role grant.',
           NOW(), NOW(), gen_random_uuid()
    FROM created_role
    WHERE (
        SELECT COUNT(*) FROM created_permissions
        WHERE "RoleId" = created_role."Id"
    ) = 2
    RETURNING "Id"
)
INSERT INTO membership_role_assignment_scopes
    ("Id", "TenantId", "RoleAssignmentId", "ScopeType", "HospitalId", "DepartmentId",
     "CreatedAtUtc", "UpdatedAtUtc", "Version")
SELECT gen_random_uuid(), {_sql_literal(tenant_a)}::uuid, created_assignment."Id",
       'Department', {_sql_literal(hospital_a)}::uuid, {_sql_literal(department_a)}::uuid,
       NOW(), NOW(), gen_random_uuid()
FROM created_assignment
RETURNING "RoleAssignmentId";
"""
    seed_command = [
        "docker", "compose",
        "--project-name", "heapcare-fullstack-ci",
        "--env-file", str(ENV_FILE),
        "-f", str(LOCAL_ROOT / "docker-compose.yml"),
        "-f", str(LOCAL_ROOT / "docker-compose.observability.yml"),
        "exec", "-T", "postgres",
        "psql", "-U", "compilecare", "-d", "compilecare",
        "-v", "ON_ERROR_STOP=1", "-At", "-c", seed_sql,
    ]
    seed_result = subprocess.run(
        seed_command, capture_output=True, text=True, check=False, timeout=30
    )
    if seed_result.returncode != 0:
        safe_error = (seed_result.stderr or seed_result.stdout or "no database output")[-2000:]
        raise RuntimeError(f"Could not seed the synthetic-only billing identity assignment: {safe_error}")
    if not seed_result.stdout.strip():
        raise RuntimeError("The synthetic billing identity role assignment fixture was not inserted.")

    billing_patient_identity = require_status(
        "PatientRegistrar reads minimum Name and selected-Hospital MRN from the invoice",
        api.call("GET", patient_identity_path, tokens["patient-registrar"], tenant_a),
        200,
    )
    if (
        set(billing_patient_identity) != {"patientName", "medicalRecordNumber"}
        or not billing_patient_identity.get("patientName")
        or not billing_patient_identity.get("medicalRecordNumber")
    ):
        raise AssertionError(
            "The Billing identity endpoint must return only PatientName and selected-Hospital MRN: "
            f"{billing_patient_identity!r}"
        )
    billing_patient_name = billing_patient_identity["patientName"]
    billing_patient_mrn = billing_patient_identity["medicalRecordNumber"]

    billing_ledger_path = f"/api/v1/hospitals/{hospital_a}/billing/patient-ledger/search"
    billing_ledger = require_status(
        "PatientRegistrar searches the Department A ledger by exact local MRN",
        api.call(
            "POST",
            billing_ledger_path,
            tokens["patient-registrar"],
            tenant_a,
            {
                "searchText": billing_patient_mrn,
                "departmentId": department_a,
                "page": 1,
                "pageSize": 100,
            },
        ),
        200,
    )
    billing_ledger_items = billing_ledger.get("items", [])
    if (
        billing_ledger.get("pageSize") != 25
        or not any(
            item.get("invoiceNumber") == invoice_number
            and item.get("patientName") == billing_patient_name
            and item.get("medicalRecordNumber") == billing_patient_mrn
            for item in billing_ledger_items
        )
    ):
        raise AssertionError(
            "The bounded MRN ledger result did not include only the selected-Hospital invoice identity: "
            f"{billing_ledger!r}"
        )

    ledger_peer_department_status, ledger_peer_department_body, _ = api.call(
        "POST",
        billing_ledger_path,
        tokens["patient-registrar"],
        tenant_a,
        {
            "searchText": billing_patient_mrn,
            "departmentId": department_a_sibling,
            "page": 1,
            "pageSize": 25,
        },
    )
    if ledger_peer_department_status != 404:
        raise AssertionError(
            "Department A billing identity assignment must not search the peer Department; "
            f"received HTTP {ledger_peer_department_status}."
        )
    if billing_patient_mrn in json.dumps(ledger_peer_department_body):
        raise AssertionError("A peer-Department ledger denial disclosed the patient's MRN.")

    ledger_peer_hospital_status, ledger_peer_hospital_body, _ = api.call(
        "POST",
        f"/api/v1/hospitals/{hospital_b}/billing/patient-ledger/search",
        tokens["patient-registrar"],
        tenant_a,
        {
            "searchText": billing_patient_mrn,
            "page": 1,
            "pageSize": 25,
        },
    )
    if ledger_peer_hospital_status != 404:
        raise AssertionError(
            "Department-scoped billing identity assignment must not search a peer Hospital; "
            f"received HTTP {ledger_peer_hospital_status}."
        )
    if billing_patient_mrn in json.dumps(ledger_peer_hospital_body):
        raise AssertionError("A peer-Hospital ledger denial disclosed the patient's MRN.")

    invoice_for_visit = require_status(
        "PatientRegistrar can resume the existing visit invoice",
        api.call(
            "GET",
            f"/api/v1/hospitals/{hospital_a}/billing/visits/{queue_entry_id}/invoice",
            tokens["patient-registrar"],
            tenant_a,
        ),
        200,
    )
    if invoice_for_visit.get("id") != invoice_id:
        raise AssertionError("Visit-to-invoice lookup did not return the issued invoice.")

    duplicate_invoice_status, _, _ = api.call(
        "POST",
        invoice_path,
        tokens["patient-registrar"],
        tenant_a,
        {
            "queueEntryId": queue_entry_id,
            "lines": [{"serviceItemId": service_item_id, "quantity": 1}],
        },
    )
    if duplicate_invoice_status != 409:
        raise AssertionError(
            f"Duplicate invoice issue must return HTTP 409; received {duplicate_invoice_status}."
        )

    expect_api_status(
        "FacilityManager cannot issue an OPD invoice",
        api,
        "POST",
        invoice_path,
        tokens["facility-manager"],
        tenant_a,
        403,
        {
            "queueEntryId": queue_entry_id,
            "lines": [{"serviceItemId": service_item_id, "quantity": 1}],
        },
    )

    # Read and payment permissions remain distinct from clinical and
    # facility read access, even within the same hospital tenant.
    expect_api_status(
        "ClinicalUser cannot read the cashier invoice",
        api,
        "GET",
        f"/api/v1/hospitals/{hospital_a}/billing/invoices/{invoice_id}",
        tokens["clinical-user"],
        tenant_a,
        403,
    )
    expect_api_status(
        "FacilityViewer cannot read the cashier invoice",
        api,
        "GET",
        f"/api/v1/hospitals/{hospital_a}/billing/invoices/{invoice_id}",
        tokens["facility-viewer"],
        tenant_a,
        403,
    )

    payments_path = f"/api/v1/hospitals/{hospital_a}/billing/invoices/{invoice_id}/payments"
    expect_api_status(
        "ClinicalUser cannot record an OPD payment",
        api,
        "POST",
        payments_path,
        tokens["clinical-user"],
        tenant_a,
        403,
        {"amount": 100.0, "method": "Cash", "reference": None},
    )
    partial_payment = require_status(
        "PatientRegistrar can record a partial OPD cash payment",
        api.call(
            "POST",
            payments_path,
            tokens["patient-registrar"],
            tenant_a,
            {"amount": 200.0, "method": "Cash", "reference": None},
        ),
        201,
    )
    partial_invoice = require_status(
        "PatientRegistrar can read the partially settled OPD invoice",
        api.call(
            "GET",
            f"/api/v1/hospitals/{hospital_a}/billing/invoices/{invoice_id}",
            tokens["patient-registrar"],
            tenant_a,
        ),
        200,
    )
    if (
        partial_invoice.get("status") != "PartiallyPaid"
        or partial_invoice.get("amountPaid") != 200.0
        or partial_invoice.get("balanceDue") != 300.0
    ):
        raise AssertionError(f"OPD partial settlement has an unexpected state: {partial_invoice!r}")

    payment_reference = f"CI-UPI-{suffix.upper()}"
    final_payment = require_status(
        "PatientRegistrar can settle the remaining OPD invoice balance",
        api.call(
            "POST",
            payments_path,
            tokens["patient-registrar"],
            tenant_a,
            {"amount": 300.0, "method": "UPI", "reference": payment_reference},
        ),
        201,
    )
    final_payment_id = final_payment.get("id")
    if not final_payment_id:
        raise AssertionError("Final OPD payment did not return a payment ID.")

    paid_invoice = require_status(
        "PatientRegistrar can read the fully settled OPD invoice",
        api.call(
            "GET",
            f"/api/v1/hospitals/{hospital_a}/billing/invoices/{invoice_id}",
            tokens["patient-registrar"],
            tenant_a,
        ),
        200,
    )
    if (
        paid_invoice.get("status") != "Paid"
        or paid_invoice.get("amountPaid") != 500.0
        or paid_invoice.get("balanceDue") != 0.0
    ):
        raise AssertionError(f"OPD invoice was not fully settled: {paid_invoice!r}")

    payment_history = require_status(
        "PatientRegistrar can read OPD invoice payment history",
        api.call(
            "GET",
            payments_path,
            tokens["patient-registrar"],
            tenant_a,
        ),
        200,
    )
    if (
        not isinstance(payment_history, list)
        or len(payment_history) != 2
        or sum(item.get("amount", 0) for item in payment_history) != 500.0
    ):
        raise AssertionError(f"OPD payment history is incomplete or inconsistent: {payment_history!r}")

    receipt = require_status(
        "PatientRegistrar can retrieve the final OPD payment receipt",
        api.call(
            "GET",
            f"/api/v1/hospitals/{hospital_a}/billing/payments/{final_payment_id}/receipt",
            tokens["patient-registrar"],
            tenant_a,
        ),
        200,
    )
    receipt_number = receipt.get("receiptNumber")
    if (
        not receipt_number
        or receipt.get("invoiceNumber") != invoice_number
        or receipt.get("amount") != 300.0
        or receipt.get("method") != "UPI"
        or receipt.get("reference") != payment_reference
    ):
        raise AssertionError(f"OPD payment receipt is inconsistent with the payment ledger: {receipt!r}")

    daily_collection = require_status(
        "PatientRegistrar can read the synthetic OPD daily collection",
        api.call(
            "GET",
            f"/api/v1/hospitals/{hospital_a}/billing/reports/daily-collection"
            f"?businessDate={queue_date}&timeZoneId=Asia%2FKolkata",
            tokens["patient-registrar"],
            tenant_a,
        ),
        200,
    )
    if (
        daily_collection.get("totalCollected") != 500.0
        or daily_collection.get("paymentCount") != 2
        or daily_collection.get("byMethod", {}).get("Cash") != 200.0
        or daily_collection.get("byMethod", {}).get("UPI") != 300.0
    ):
        raise AssertionError(f"OPD daily collection does not match the synthetic payment ledger: {daily_collection!r}")

    # Publish one synthetic provider slot using the real staff and scheduling
    # endpoints. Leave the slot unbooked so the PatientRegistrar browser journey
    # performs the actual booking and appointment check-in.
    appointment_zone = ZoneInfo("Asia/Kolkata")
    # Keep the first browser-booking slot future-dated without consuming the
    # entire API check-in window. The later synthetic guard session begins at
    # max(now + 5 minutes, appointment_end); a 10-minute initial lead keeps
    # that adjacent, non-overlapping guard slot inside the API's +30-minute
    # window even after the earlier identity, invitation and billing checks.
    appointment_start = (
        datetime.now(appointment_zone) + timedelta(minutes=10)
    ).replace(second=0, microsecond=0)
    # Keep two consecutive slots in this one browser-booking session. The API
    # cancellation lifecycle consumes the first; the browser must book the
    # second because a cancelled appointment deliberately does not release
    # its original slot for reuse.
    appointment_end = appointment_start + timedelta(minutes=10)
    if appointment_end.date() != appointment_start.date():
        # Never publish a local availability window that wraps over midnight.
        # Moving to the next local midnight keeps this test slot future-dated
        # and within the API's pre-check-in acceptance window.
        next_local_date = appointment_start.date() + timedelta(days=1)
        appointment_start = datetime(
            next_local_date.year, next_local_date.month, next_local_date.day,
            0, 0, tzinfo=appointment_zone
        )
        appointment_end = appointment_start + timedelta(minutes=10)
    appointment_date = appointment_start.date().isoformat()

    provider_profile = require_status(
        "HospitalAdmin can create a synthetic assigned OPD provider profile",
        api.call(
            "POST",
            "/api/v1/staff",
            tokens["shared"],
            tenant_a,
            {
                "staffCode": f"CI-APPT-{suffix.upper()}",
                "givenName": "HeapCare",
                "middleName": "CI",
                "familyName": "Consultant",
                "providerDesignation": "Consultant",
                "hospitalId": hospital_a,
                "departmentId": department_a,
                "effectiveFrom": appointment_date,
            },
        ),
        201,
    )
    provider_staff_id = provider_profile.get("id")
    if not provider_staff_id:
        raise AssertionError("Synthetic provider profile did not return a staff ID.")
    provider_assignments = provider_profile.get("assignments", [])
    if not any(
        assignment.get("hospitalId") == hospital_a
        and assignment.get("departmentId") == department_a
        and assignment.get("isActive") is True
        for assignment in provider_assignments
    ):
        raise AssertionError("Synthetic provider profile did not receive its active department assignment.")

    expect_api_status(
        "PatientRegistrar cannot create a provider staff profile",
        api,
        "POST",
        "/api/v1/staff",
        tokens["patient-registrar"],
        tenant_a,
        403,
        {
            "staffCode": f"CI-APPT-DENIED-{suffix.upper()}",
            "givenName": "Forbidden",
            "middleName": None,
            "familyName": "Provider",
            "providerDesignation": "Consultant",
            "hospitalId": hospital_a,
            "departmentId": department_a,
            "effectiveFrom": appointment_date,
        },
    )

    availability_path = f"/api/v1/hospitals/{hospital_a}/availability-sessions"
    availability_payload = {
        "departmentId": department_a,
        "providerStaffId": provider_staff_id,
        "localDate": appointment_date,
        "startLocalTime": appointment_start.time().isoformat(timespec="seconds"),
        "endLocalTime": appointment_end.time().isoformat(timespec="seconds"),
        "slotDurationMinutes": 5,
        "timeZoneId": "Asia/Kolkata",
    }
    expect_api_status(
        "FacilityManager cannot publish provider availability",
        api,
        "POST",
        availability_path,
        tokens["facility-manager"],
        tenant_a,
        403,
        availability_payload,
    )
    provider_session = require_status(
        "HospitalAdmin can publish the synthetic provider availability session",
        api.call(
            "POST",
            availability_path,
            tokens["shared"],
            tenant_a,
            availability_payload,
        ),
        201,
    )
    appointment_session_id = provider_session.get("id")
    if not appointment_session_id:
        raise AssertionError("Synthetic availability session did not return its ID.")

    availability_query = (
        f"?date={appointment_date}&departmentId={department_a}&page=1&pageSize=25"
    )
    registrar_availability = require_status(
        "PatientRegistrar can discover published provider availability",
        api.call(
            "GET",
            availability_path + availability_query,
            tokens["patient-registrar"],
            tenant_a,
        ),
        200,
    )
    if not any(
        item.get("id") == appointment_session_id
        for item in registrar_availability.get("items", [])
    ):
        raise AssertionError("PatientRegistrar did not receive the synthetic provider availability session.")

    expect_api_status(
        "ClinicalUser cannot read provider availability",
        api,
        "GET",
        availability_path + availability_query,
        tokens["clinical-user"],
        tenant_a,
        403,
    )
    provider_slots = require_status(
        "PatientRegistrar can retrieve the published provider slots",
        api.call(
            "GET",
            f"{availability_path}/{appointment_session_id}/slots",
            tokens["patient-registrar"],
            tenant_a,
        ),
        200,
    )
    available_provider_slots = [
        item for item in provider_slots if item.get("isAvailable") is True
    ]
    available_provider_slots.sort(key=lambda item: item.get("startsAtUtc") or "")
    if len(available_provider_slots) != 2:
        raise AssertionError(
            f"Expected two available synthetic appointment slots; received {provider_slots!r}"
        )
    cancellation_api_slot_starts_at_utc = available_provider_slots[0].get("startsAtUtc")
    appointment_slot_starts_at_utc = available_provider_slots[1].get("startsAtUtc")
    if not cancellation_api_slot_starts_at_utc or not appointment_slot_starts_at_utc:
        raise AssertionError("Synthetic appointment slots did not return both UTC start instants.")
    if cancellation_api_slot_starts_at_utc == appointment_slot_starts_at_utc:
        raise AssertionError("API cancellation and PatientRegistrar browser booking must use different slots.")

    appointment_patient_family_name = f"Appointment-{suffix}"
    appointment_patient_payload = {
        "givenName": "Browser",
        "middleName": "Appointment",
        "familyName": appointment_patient_family_name,
        "dateOfBirth": "1992-06-15",
    }
    appointment_duplicate_review = require_status(
        "PatientRegistrar can complete duplicate review before appointment registration",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/patients/duplicate-candidates",
            tokens["patient-registrar"],
            tenant_a,
            appointment_patient_payload,
        ),
        200,
    )
    if appointment_duplicate_review.get("evaluated") is not True or appointment_duplicate_review.get("candidates"):
        raise AssertionError(
            "The isolated appointment patient must have a completed no-match duplicate review."
        )
    appointment_patient = require_status(
        "PatientRegistrar can register a dedicated synthetic appointment patient",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/patients",
            tokens["patient-registrar"],
            tenant_a,
            appointment_patient_payload,
        ),
        201,
    )
    appointment_patient_id = appointment_patient.get("id")
    if not appointment_patient_id:
        raise AssertionError("Synthetic appointment patient registration returned no patient ID.")

    # Seed a second, explicitly assigned appointment for the verified doctor.
    # This is separate from the PatientRegistrar scheduling fixture so the
    # Clinical workspace can prove a positive My booked appointments result
    # under the doctor's own real OIDC identity.
    clinical_preview_family_name = f"ClinicalPreview-{suffix}"
    clinical_preview_patient_payload = {
        "givenName": "Browser",
        "middleName": "Clinical Preview",
        "familyName": clinical_preview_family_name,
        "dateOfBirth": "1993-07-21",
    }
    clinical_preview_duplicate_review = require_status(
        "PatientRegistrar can complete duplicate review for the clinical appointment preview patient",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/patients/duplicate-candidates",
            tokens["patient-registrar"],
            tenant_a,
            clinical_preview_patient_payload,
        ),
        200,
    )
    if (
        clinical_preview_duplicate_review.get("evaluated") is not True
        or clinical_preview_duplicate_review.get("candidates")
    ):
        raise AssertionError("The synthetic clinical preview patient must have a completed no-match duplicate review.")
    clinical_preview_patient = require_status(
        "PatientRegistrar can register a dedicated synthetic clinical preview patient",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/patients",
            tokens["patient-registrar"],
            tenant_a,
            clinical_preview_patient_payload,
        ),
        201,
    )
    clinical_preview_patient_id = clinical_preview_patient.get("id")
    if not clinical_preview_patient_id:
        raise AssertionError("Clinical preview patient registration returned no ID.")

    clinical_preview_end = appointment_start + timedelta(minutes=5)
    clinical_preview_session_payload = {
        "departmentId": department_a,
        "providerStaffId": clinical_staff_profile_id,
        "localDate": appointment_date,
        "startLocalTime": appointment_start.time().isoformat(timespec="seconds"),
        "endLocalTime": clinical_preview_end.time().isoformat(timespec="seconds"),
        "slotDurationMinutes": 5,
        "timeZoneId": "Asia/Kolkata",
    }
    clinical_preview_session = require_status(
        "HospitalAdmin can publish a provider-scoped slot for the verified clinician's appointment preview",
        api.call(
            "POST",
            availability_path,
            tokens["shared"],
            tenant_a,
            clinical_preview_session_payload,
        ),
        201,
    )
    clinical_preview_session_id = clinical_preview_session.get("id")
    if not clinical_preview_session_id:
        raise AssertionError("Clinical preview availability session returned no ID.")
    clinical_preview_slots = require_status(
        "PatientRegistrar can retrieve the verified clinician's appointment preview slot",
        api.call(
            "GET",
            f"{availability_path}/{clinical_preview_session_id}/slots",
            tokens["patient-registrar"],
            tenant_a,
        ),
        200,
    )
    available_clinical_preview_slots = [
        slot for slot in clinical_preview_slots if slot.get("isAvailable") is True
    ]
    if len(available_clinical_preview_slots) != 1:
        raise AssertionError(
            f"Expected one verified clinician preview slot; received {clinical_preview_slots!r}"
        )
    clinical_preview_slot_start = available_clinical_preview_slots[0].get("startsAtUtc")
    if not clinical_preview_slot_start:
        raise AssertionError("Clinical preview slot did not return its UTC start instant.")

    clinical_preview_appointment = require_status(
        "PatientRegistrar can book an appointment assigned to the verified clinician",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/appointments",
            tokens["patient-registrar"],
            tenant_a,
            {
                "availabilitySessionId": clinical_preview_session_id,
                "patientId": clinical_preview_patient_id,
                "slotStartsAtUtc": clinical_preview_slot_start,
                "reason": "Synthetic real-OIDC assigned appointment worklist acceptance",
            },
        ),
        201,
    )
    if (
        clinical_preview_appointment.get("patientId") != clinical_preview_patient_id
        or clinical_preview_appointment.get("providerStaffId") != clinical_staff_profile_id
        or clinical_preview_appointment.get("status") != "Booked"
    ):
        raise AssertionError(
            "Synthetic clinical preview appointment was not assigned to the verified clinician as Booked."
        )

    # Cancellation lifecycle acceptance reserves the first slot from the
    # two-slot provider session. A cancelled appointment does not release its
    # slot, so the browser journey uses the distinct second slot below.
    cancellation_api_appointment = require_status(
        "PatientRegistrar can book a synthetic appointment for cancellation acceptance",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/appointments",
            tokens["patient-registrar"],
            tenant_a,
            {
                "availabilitySessionId": appointment_session_id,
                "patientId": appointment_patient_id,
                "slotStartsAtUtc": cancellation_api_slot_starts_at_utc,
                "reason": "Synthetic cancellation lifecycle acceptance",
            },
        ),
        201,
    )
    cancellation_api_appointment_id = cancellation_api_appointment.get("id")
    if not cancellation_api_appointment_id:
        raise AssertionError("Synthetic cancellation appointment returned no ID.")

    expect_api_status(
        "FacilityManager cannot cancel a booked appointment",
        api,
        "POST",
        f"/api/v1/hospitals/{hospital_a}/appointments/{cancellation_api_appointment_id}/cancel",
        tokens["facility-manager"],
        tenant_a,
        403,
    )
    expect_api_status(
        "ClinicalUser cannot cancel a booked appointment",
        api,
        "POST",
        f"/api/v1/hospitals/{hospital_a}/appointments/{cancellation_api_appointment_id}/cancel",
        tokens["clinical-user"],
        tenant_a,
        403,
    )

    cancelled_api_appointment = require_status(
        "PatientRegistrar can cancel a booked appointment",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/appointments/{cancellation_api_appointment_id}/cancel",
            tokens["patient-registrar"],
            tenant_a,
        ),
        200,
    )
    if cancelled_api_appointment.get("status") != "Cancelled":
        raise AssertionError(f"Appointment cancellation did not persist Cancelled status: {cancelled_api_appointment!r}")

    repeat_cancel_status, _, _ = api.call(
        "POST",
        f"/api/v1/hospitals/{hospital_a}/appointments/{cancellation_api_appointment_id}/cancel",
        tokens["patient-registrar"],
        tenant_a,
    )
    if repeat_cancel_status != 409:
        raise AssertionError(f"Repeated appointment cancellation must return HTTP 409; received {repeat_cancel_status}.")

    cancelled_check_in_status, _, _ = api.call(
        "POST",
        f"/api/v1/hospitals/{hospital_a}/appointments/{cancellation_api_appointment_id}/check-in",
        tokens["patient-registrar"],
        tenant_a,
    )
    if cancelled_check_in_status != 409:
        raise AssertionError(f"Cancelled appointment check-in must return HTTP 409; received {cancelled_check_in_status}.")

    cancelled_reschedule_status, _, _ = api.call(
        "POST",
        f"/api/v1/hospitals/{hospital_a}/appointments/{cancellation_api_appointment_id}/reschedule",
        tokens["patient-registrar"],
        tenant_a,
        {
            "availabilitySessionId": appointment_session_id,
            "patientId": appointment_patient_id,
            "slotStartsAtUtc": cancellation_api_slot_starts_at_utc,
            "reason": "Must not revive cancelled appointment",
        },
    )
    if cancelled_reschedule_status != 409:
        raise AssertionError(f"Cancelled appointment reschedule must return HTTP 409; received {cancelled_reschedule_status}.")

    cancelled_api_readback = require_status(
        "PatientRegistrar can read the retained cancelled appointment",
        api.call(
            "GET",
            f"/api/v1/hospitals/{hospital_a}/appointments/{cancellation_api_appointment_id}",
            tokens["patient-registrar"],
            tenant_a,
        ),
        200,
    )
    if cancelled_api_readback.get("status") != "Cancelled":
        raise AssertionError(f"Cancelled appointment was unexpectedly revived: {cancelled_api_readback!r}")

    # Cancellation/check-in guard scenarios use a distinct synthetic provider.
    # This keeps their slots independent of the browser-booking session above,
    # including when the first session rolls forward to midnight. The checked-in
    # guard is kept close to "now" so it always remains inside the API's
    # -60/+30-minute check-in window during this longer acceptance script.
    cancellation_provider_profile = require_status(
        "HospitalAdmin can create a separate provider for appointment cancellation guard acceptance",
        api.call(
            "POST",
            "/api/v1/staff",
            tokens["shared"],
            tenant_a,
            {
                "staffCode": f"CI-APPT-CANCEL-{suffix.upper()}",
                "givenName": "HeapCare",
                "middleName": "Cancellation",
                "familyName": "Guard",
                "providerDesignation": "Consultant",
                "hospitalId": hospital_a,
                "departmentId": department_a,
                "effectiveFrom": datetime.now(appointment_zone).date().isoformat(),
            },
        ),
        201,
    )
    cancellation_provider_staff_id = cancellation_provider_profile.get("id")
    if not cancellation_provider_staff_id:
        raise AssertionError("Cancellation guard provider profile did not return a staff ID.")
    if not any(
        assignment.get("hospitalId") == hospital_a
        and assignment.get("departmentId") == department_a
        and assignment.get("isActive") is True
        for assignment in cancellation_provider_profile.get("assignments", [])
    ):
        raise AssertionError("Cancellation guard provider profile did not receive its active department assignment.")

    # A separate provider means no overlap with the original browser-booking
    # session is required. Start 10 minutes ahead and retain a 15-minute local
    # session; if it crosses midnight, use the next local midnight.
    cancellation_session_start = (
        datetime.now(appointment_zone) + timedelta(minutes=10)
    ).replace(second=0, microsecond=0)
    cancellation_session_end = cancellation_session_start + timedelta(minutes=15)
    if cancellation_session_end.date() != cancellation_session_start.date():
        # The integration script can reach this phase minutes after the first
        # session was generated. If the second slot now crosses midnight,
        # move it to the next local midnight rather than reusing the first
        # session's localDate with a wrapped end time.
        next_local_date = cancellation_session_start.date() + timedelta(days=1)
        cancellation_session_start = datetime(
            next_local_date.year, next_local_date.month, next_local_date.day,
            0, 0, tzinfo=appointment_zone
        )
        cancellation_session_end = cancellation_session_start + timedelta(minutes=15)
    cancellation_session_date = cancellation_session_start.date().isoformat()
    if cancellation_session_end.date() != cancellation_session_start.date():
        raise AssertionError("Cancellation acceptance availability must remain within one local date.")
    cancellation_session_payload = {
        "departmentId": department_a,
        "providerStaffId": cancellation_provider_staff_id,
        "localDate": cancellation_session_date,
        "startLocalTime": cancellation_session_start.time().isoformat(timespec="seconds"),
        "endLocalTime": cancellation_session_end.time().isoformat(timespec="seconds"),
        "slotDurationMinutes": 5,
        "timeZoneId": "Asia/Kolkata",
    }
    cancellation_session = require_status(
        "HospitalAdmin can publish separate appointment cancellation acceptance slots",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/availability-sessions",
            tokens["shared"],
            tenant_a,
            cancellation_session_payload,
        ),
        201,
    )
    cancellation_session_id = cancellation_session.get("id")
    if not cancellation_session_id:
        raise AssertionError("Cancellation acceptance availability session returned no ID.")

    cancellation_slots = require_status(
        "PatientRegistrar can read cancellation acceptance slots",
        api.call(
            "GET",
            f"/api/v1/hospitals/{hospital_a}/availability-sessions/{cancellation_session_id}/slots",
            tokens["patient-registrar"],
            tenant_a,
        ),
        200,
    )
    available_cancellation_slots = [slot for slot in cancellation_slots if slot.get("isAvailable") is True]
    available_cancellation_slots.sort(key=lambda slot: slot.get("startsAtUtc") or "")
    if len(available_cancellation_slots) != 3:
        raise AssertionError(
            f"Expected three available synthetic cancellation slots; received {cancellation_slots!r}"
        )

    cancellation_ui_family_name = f"ManagementCancel-{suffix}"
    cancellation_ui_patient_payload = {
        "givenName": "Browser",
        "middleName": "Management",
        "familyName": cancellation_ui_family_name,
        "dateOfBirth": "1991-04-23",
    }
    cancellation_ui_duplicate_review = require_status(
        "PatientRegistrar can complete duplicate review for the appointment-management synthetic patient",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/patients/duplicate-candidates",
            tokens["patient-registrar"],
            tenant_a,
            cancellation_ui_patient_payload,
        ),
        200,
    )
    if (
        cancellation_ui_duplicate_review.get("evaluated") is not True
        or cancellation_ui_duplicate_review.get("candidates")
    ):
        raise AssertionError("Appointment-management synthetic patient must have a completed no-match duplicate review.")

    cancellation_ui_patient = require_status(
        "PatientRegistrar can register a dedicated appointment-management patient",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/patients",
            tokens["patient-registrar"],
            tenant_a,
            cancellation_ui_patient_payload,
        ),
        201,
    )
    cancellation_ui_patient_id = cancellation_ui_patient.get("id")
    if not cancellation_ui_patient_id:
        raise AssertionError("Appointment-management synthetic patient returned no ID.")

    cancellation_ui_appointment = require_status(
        "PatientRegistrar can book the separate appointment reserved for browser cancellation",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/appointments",
            tokens["patient-registrar"],
            tenant_a,
            {
                "availabilitySessionId": cancellation_session_id,
                "patientId": cancellation_ui_patient_id,
                # Keep the first chronological slot for the checked-in
                # guard so it retains margin inside the API's 60-minute window.
                "slotStartsAtUtc": available_cancellation_slots[1].get("startsAtUtc"),
                "reason": "Synthetic browser cancellation acceptance",
            },
        ),
        201,
    )
    cancellation_ui_appointment_id = cancellation_ui_appointment.get("id")
    if not cancellation_ui_appointment_id:
        raise AssertionError("Browser cancellation appointment returned no ID.")
    if cancellation_ui_appointment.get("status") != "Booked":
        raise AssertionError(f"Browser cancellation appointment was not Booked: {cancellation_ui_appointment!r}")

    check_in_slot_starts_at_utc = available_cancellation_slots[0].get("startsAtUtc")
    if not check_in_slot_starts_at_utc:
        raise AssertionError("Synthetic checked-in cancellation slot did not return its UTC start instant.")
    check_in_slot_utc = datetime.fromisoformat(check_in_slot_starts_at_utc.replace("Z", "+00:00"))
    now_utc = datetime.now(timezone.utc)
    minutes_until_check_in_slot = (check_in_slot_utc - now_utc).total_seconds() / 60
    if not -50 <= minutes_until_check_in_slot <= 25:
        raise AssertionError(
            "The synthetic check-in guard slot must remain inside the API's -60/+30 minute window with safety margin; "
            f"minutes_until={minutes_until_check_in_slot:.1f}, "
            f"slot_utc={check_in_slot_utc.isoformat()}, now_utc={now_utc.isoformat()}."
        )

    checked_in_guard_appointment = require_status(
        "PatientRegistrar can book a synthetic appointment for cancellation-after-check-in acceptance",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/appointments",
            tokens["patient-registrar"],
            tenant_a,
            {
                "availabilitySessionId": cancellation_session_id,
                "patientId": appointment_patient_id,
                "slotStartsAtUtc": check_in_slot_starts_at_utc,
                "reason": "Synthetic cancellation after check-in acceptance",
            },
        ),
        201,
    )
    checked_in_guard_appointment_id = checked_in_guard_appointment.get("id")
    if not checked_in_guard_appointment_id:
        raise AssertionError("Checked-in cancellation guard appointment returned no ID.")

    checked_in_guard_queue = require_status(
        "PatientRegistrar can check in the appointment reserved for cancellation guard acceptance",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/appointments/{checked_in_guard_appointment_id}/check-in",
            tokens["patient-registrar"],
            tenant_a,
        ),
        200,
    )
    checked_in_guard_queue_id = checked_in_guard_queue.get("id")
    if not checked_in_guard_queue_id:
        raise AssertionError("Checked-in cancellation guard did not return a queue-entry ID.")

    checked_in_cancel_status, _, _ = api.call(
        "POST",
        f"/api/v1/hospitals/{hospital_a}/appointments/{checked_in_guard_appointment_id}/cancel",
        tokens["patient-registrar"],
        tenant_a,
    )
    if checked_in_cancel_status != 409:
        raise AssertionError(
            f"Cancelling an appointment after check-in must return HTTP 409; received {checked_in_cancel_status}."
        )

    checked_in_guard_readback = require_status(
        "PatientRegistrar can read the appointment retained after checked-in cancellation denial",
        api.call(
            "GET",
            f"/api/v1/hospitals/{hospital_a}/appointments/{checked_in_guard_appointment_id}",
            tokens["patient-registrar"],
            tenant_a,
        ),
        200,
    )
    if checked_in_guard_readback.get("status") != "Booked":
        raise AssertionError(
            f"Checked-in appointment should remain Booked after cancellation denial: {checked_in_guard_readback!r}"
        )

    queue_date = checked_in_guard_queue.get("queueDateLocal")
    checked_in_queue_page = require_status(
        "PatientRegistrar can verify the checked-in appointment queue entry remains present",
        api.call(
            "GET",
            f"/api/v1/hospitals/{hospital_a}/queue"
            f"?departmentId={department_a}&date={queue_date}&page=1&pageSize=50",
            tokens["patient-registrar"],
            tenant_a,
        ),
        200,
    )
    if not any(item.get("id") == checked_in_guard_queue_id for item in checked_in_queue_page.get("items", [])):
        raise AssertionError("Cancellation denial removed or hid the checked-in appointment queue entry.")

    # Tenant data and permissions must follow the selected persisted membership.
    list_a = require_status(
        "List hospitals in tenant A",
        api.call("GET", "/api/v1/hospitals", tokens["shared"], tenant_a),
        200,
    )
    list_b = require_status(
        "List hospitals in tenant B",
        api.call("GET", "/api/v1/hospitals", tokens["shared"], tenant_b),
        200,
    )
    ids_a = {item["id"] for item in list_a.get("items", [])}
    ids_b = {item["id"] for item in list_b.get("items", [])}
    if ids_a != {hospital_a} or ids_b != {hospital_b}:
        raise AssertionError(
            f"Tenant data isolation failed: tenant A IDs={ids_a!r}; tenant B IDs={ids_b!r}"
        )

    expect_api_status(
        "Tenant A identity cannot read tenant B hospital",
        api, "GET", f"/api/v1/hospitals/{hospital_b}", tokens["shared"], tenant_a, 404
    )
    expect_api_status(
        "Tenant B identity cannot read tenant A hospital",
        api, "GET", f"/api/v1/hospitals/{hospital_a}", tokens["shared"], tenant_b, 404
    )
    expect_api_status(
        "FacilityViewer cannot create a hospital",
        api, "POST", "/api/v1/hospitals", tokens["shared"], tenant_b, 403
    )
    # PlatformOperator status does not substitute for tenant permissions.
    # This principal has FacilityViewer only in Tenant A: it can read A but
    # cannot create facilities or select Tenant B.
    expect_api_status(
        "PlatformOperator FacilityViewer cannot create a hospital",
        api, "POST", "/api/v1/hospitals", tokens["platform"], tenant_a, 403,
        {"name": "CI Forbidden Platform Hospital", "code": f"PLATFORM-{suffix.upper()}"}
    )
    expect_api_status(
        "PlatformOperator without Tenant B membership cannot select Tenant B",
        api, "GET", "/api/v1/hospitals", tokens["platform"], tenant_b, 403
    )

    expect_api_status(
        "Authenticated request without tenant selection is rejected",
        api, "GET", "/api/v1/hospitals", tokens["shared"], None, 400
    )

    # A tenant administrator cannot mutate a membership owned by another tenant.
    expect_api_status(
        "Tenant A administrator cannot update tenant B membership",
        api, "PUT", f"/api/v1/tenant/memberships/{membership_b}",
        tokens["tenant-a-admin"], tenant_a, 404,
        {"role": "FacilityViewer", "scopes": [{"scopeType": "Tenant"}]}
    )
    expect_api_status(
        "Tenant B administrator cannot update tenant A membership",
        api, "PUT", f"/api/v1/tenant/memberships/{membership_a}",
        tokens["tenant-b-admin"], tenant_b, 404,
        {"role": "FacilityViewer", "scopes": [{"scopeType": "Tenant"}]}
    )

    # Revocation takes effect on the next request without invalidating access to
    # the user's independent membership in tenant A.
    require_status(
        "Deactivate tenant B membership",
        api.call(
            "POST",
            f"/api/v1/tenant/memberships/{membership_b}/deactivate",
            tokens["tenant-b-admin"],
            tenant_b,
        ),
        200,
    )
    expect_api_status(
        "Deactivated tenant B membership is denied",
        api, "GET", "/api/v1/hospitals", tokens["shared"], tenant_b, 403
    )
    expect_api_status(
        "Tenant A membership remains active after tenant B revocation",
        api, "GET", "/api/v1/hospitals", tokens["shared"], tenant_a, 200
    )
    inactive_contexts = require_status(
        "List contexts after tenant B revocation",
        api.call("GET", "/api/v1/me/tenant-contexts?page=1&pageSize=50", tokens["shared"]),
        200,
    )
    remaining = inactive_contexts.get("items", [])
    if inactive_contexts.get("totalCount") != 1 or len(remaining) != 1 or remaining[0].get("tenantId") != tenant_a:
        raise AssertionError(f"Inactive tenant membership remained visible: {inactive_contexts!r}")

    require_status(
        "Reactivate tenant B membership",
        api.call(
            "POST",
            f"/api/v1/tenant/memberships/{membership_b}/reactivate",
            tokens["tenant-b-admin"],
            tenant_b,
        ),
        200,
    )
    expect_api_status(
        "Reactivated tenant B membership regains its own tenant access",
        api, "GET", "/api/v1/hospitals", tokens["shared"], tenant_b, 200
    )

    # Create an isolated signed OPD encounter exclusively for the real-browser IPD workflow.
    # It is separate from the API admission-request fixture above so the UI test starts
    # with no pre-existing request for its encounter.
    ipd_ui_patient_family_name = f"IPD-UI-{suffix.upper()}"
    ipd_ui_patient_payload = {
        "givenName": "CI",
        "middleName": "Synthetic",
        "familyName": ipd_ui_patient_family_name,
        "dateOfBirth": "1994-08-21",
    }
    ipd_ui_duplicate_review = require_status(
        "PatientRegistrar reviews the isolated IPD browser patient",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/patients/duplicate-candidates",
            tokens["patient-registrar"],
            tenant_a,
            ipd_ui_patient_payload,
        ),
        200,
    )
    if ipd_ui_duplicate_review.get("evaluated") is not True or ipd_ui_duplicate_review.get("candidates"):
        raise AssertionError("The isolated IPD browser patient must pass duplicate review with no matches.")

    ipd_ui_patient = require_status(
        "PatientRegistrar registers the isolated IPD browser patient",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/patients",
            tokens["patient-registrar"],
            tenant_a,
            ipd_ui_patient_payload,
        ),
        201,
    )
    ipd_ui_patient_id = ipd_ui_patient.get("id")
    if not ipd_ui_patient_id:
        raise AssertionError("The isolated IPD browser patient registration returned no ID.")

    ipd_ui_walk_in = require_status(
        "PatientRegistrar creates the isolated IPD browser queue entry",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/queue/walk-ins",
            tokens["patient-registrar"],
            tenant_a,
            {
                "departmentId": department_a,
                "patientId": ipd_ui_patient_id,
                "timeZoneId": "Asia/Kolkata",
            },
        ),
        201,
    )
    ipd_ui_queue_entry_id = ipd_ui_walk_in.get("id")
    if not ipd_ui_queue_entry_id:
        raise AssertionError("The isolated IPD browser walk-in returned no queue-entry ID.")

    require_status(
        "PatientRegistrar calls the isolated IPD browser queue entry",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/queue/{ipd_ui_queue_entry_id}/call",
            tokens["patient-registrar"],
            tenant_a,
            {"reason": None},
        ),
        200,
    )
    started_ipd_ui_queue = require_status(
        "PatientRegistrar starts the isolated IPD browser queue entry",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/queue/{ipd_ui_queue_entry_id}/start",
            tokens["patient-registrar"],
            tenant_a,
            {"reason": None},
        ),
        200,
    )
    ipd_ui_queue_token_number = started_ipd_ui_queue.get("tokenNumber")
    ipd_ui_queue_date_local = started_ipd_ui_queue.get("queueDateLocal")
    if (
        started_ipd_ui_queue.get("status") != "InProgress"
        or not ipd_ui_queue_token_number
        or not ipd_ui_queue_date_local
    ):
        raise AssertionError("The isolated IPD browser queue entry is missing its active status, token or local date.")

    ipd_ui_encounter = require_status(
        "ClinicalUser creates the isolated IPD browser encounter",
        api.call(
            "POST",
            f"/api/v1/hospitals/{hospital_a}/opd/queue/{ipd_ui_queue_entry_id}/encounter",
            tokens["clinical-user"],
            tenant_a,
        ),
        201,
    )
    ipd_ui_encounter_id = ipd_ui_encounter.get("id")
    if (
        not ipd_ui_encounter_id
        or ipd_ui_encounter.get("status") != "InProgress"
        or ipd_ui_encounter.get("createdBySubject") != subjects["clinical-user"]
        or ipd_ui_encounter.get("patientId") != ipd_ui_patient_id
    ):
        raise AssertionError("The isolated IPD browser encounter has unexpected patient, status or author attribution.")

    ipd_ui_encounter_path = f"/api/v1/hospitals/{hospital_a}/opd/encounters/{ipd_ui_encounter_id}"
    ipd_ui_note = {
        "chiefComplaint": "CI synthetic admission-request browser fixture",
        "history": "Automated browser acceptance placeholder only.",
        "examination": "No clinical findings recorded in this synthetic fixture.",
        "assessment": "Synthetic browser admission-request assessment only.",
        "plan": "No care instruction; this fixture validates the admission-request workflow only.",
    }
    require_status(
        "ClinicalUser saves the isolated IPD browser encounter note",
        api.call(
            "PUT",
            ipd_ui_encounter_path + "/note",
            tokens["clinical-user"],
            tenant_a,
            ipd_ui_note,
        ),
        200,
    )
    ipd_ui_signed_encounter = require_status(
        "Verified ClinicalUser signs the isolated IPD browser encounter",
        api.call(
            "POST",
            ipd_ui_encounter_path + "/sign",
            tokens["clinical-user"],
            tenant_a,
        ),
        200,
    )
    if (
        ipd_ui_signed_encounter.get("status") != "Signed"
        or not ipd_ui_signed_encounter.get("signedAtUtc")
        or ipd_ui_signed_encounter.get("signedBySubject") != subjects["clinical-user"]
    ):
        raise AssertionError("The isolated IPD browser encounter was not signed by the verified clinician.")

    print(
        "Prepared a separate real-Keycloak IPD browser fixture: synthetic patient, active queue, "
        "signed OPD encounter, department-scoped verified requester and separate hospital coordinator."
    )

    # Hand the same persisted two-tenant identity to the real browser PKCE
    # test through a runner-temporary file; never write credentials to the repo
    # or emit them into the Actions log.
    browser_user_file = os.environ.get("HEAPCARE_BROWSER_TEST_USER_FILE")
    if not browser_user_file:
        raise RuntimeError("HEAPCARE_BROWSER_TEST_USER_FILE must point to the runner-temporary browser credential file.")
    browser_user_path = Path(browser_user_file)
    browser_user_path.parent.mkdir(parents=True, exist_ok=True)
    # Prepare a separate first-TenantAdmin invitation for the real browser journey.
    # This is a dedicated synthetic tenant and invitee; the ordinary role and
    # invitation fixtures above remain unchanged.
    invitation_e2e_platform_token, invitation_e2e_platform_subject = user_access_token(
        usernames["platform"], password, issuer
    )
    if invitation_e2e_platform_subject != subjects["platform"]:
        raise AssertionError("The refreshed PlatformOperator token belongs to a different OIDC subject.")

    invitation_e2e_token, invitation_e2e_subject = user_access_token(
        usernames["invitation-acceptance-e2e"], password, issuer
    )
    if invitation_e2e_subject == subjects["platform"]:
        raise AssertionError("The invited browser identity must be distinct from the PlatformOperator.")

    invitation_e2e_claims = decode_jwt_payload(invitation_e2e_token)
    invitation_e2e_email = invitation_e2e_claims.get("email")
    if (
        not invitation_e2e_email
        or invitation_e2e_claims.get("email_verified") is not True
    ):
        raise AssertionError("The browser invitation identity must have one verified synthetic email claim.")

    invitation_e2e_tenant = create_tenant(
        api,
        invitation_e2e_platform_token,
        "CI Initial TenantAdmin Invitation",
        f"ci-initial-admin-{suffix}",
    )
    invitation_e2e = require_status(
        "Create the initial TenantAdmin invitation for the real browser acceptance journey",
        api.call(
            "POST",
            f"/api/v1/platform/tenants/{invitation_e2e_tenant}/initial-administrator-invitations",
            invitation_e2e_platform_token,
            payload={
                "invitedEmail": invitation_e2e_email,
                "expiresAtUtc": None,
                "reason": "Synthetic real-Keycloak browser acceptance for initial TenantAdmin onboarding.",
                "idempotencyKey": f"ci-initial-tenant-admin-browser-{suffix}",
            },
        ),
        201,
    )
    invitation_e2e_secret = invitation_e2e.get("localSecret")
    invitation_e2e_roles = invitation_e2e.get("roleAssignments", [])
    if (
        invitation_e2e.get("status") != "Pending"
        or invitation_e2e.get("deliveryStatus") != "DevelopmentHandOff"
        or not isinstance(invitation_e2e_secret, str)
        or len(invitation_e2e_secret) < 40
        or len(invitation_e2e_roles) != 1
        or invitation_e2e_roles[0].get("roleCode") != "TenantAdmin"
        or len(invitation_e2e_roles[0].get("scopes", [])) != 1
        or invitation_e2e_roles[0]["scopes"][0].get("scopeType") != "Tenant"
    ):
        raise AssertionError(
            "The browser fixture did not receive a Pending, Development-only, tenant-scoped TenantAdmin invitation."
        )

    browser_user_path.write_text(
        json.dumps(
            {
                # Preserve the original shared identity for the full patient
                # registration and cross-tenant browser journey.
                "username": usernames["shared"],
                "password": password,
                # Separate synthetic identities allow real OIDC browser tests
                # to exercise the actual persisted role for each workspace.
                "users": {
                    name: {"username": username, "password": password}
                    for name, username in usernames.items()
                },
                "initialTenantAdminInvitation": {
                    "username": usernames["invitation-acceptance-e2e"],
                    "password": password,
                    "email": invitation_e2e_email,
                    "secret": invitation_e2e_secret,
                    "tenantId": invitation_e2e_tenant,
                },
                "tenantAId": tenant_a,
                "tenantBId": tenant_b,
                "hospitalAId": hospital_a,
                "hospitalBId": hospital_b,
                "departmentAId": department_a,
                "facilityViewerMembershipId": role_memberships["FacilityViewer"],
                "vendorCode": vendor_registry_fixture["vendorCode"],
                "vendorName": vendor_registry_fixture["vendorName"],
                "queueEntryId": queue_entry_id,
                "queueTokenNumber": in_progress_queue_entry.get("tokenNumber"),
                "queueDateLocal": in_progress_queue_entry.get("queueDateLocal"),
                "patientFamilyName": duplicate_family_name,
                "billingInvoiceNumber": invoice_number,
                "billingReceiptNumber": receipt_number,
                "billingPatientName": billing_patient_name,
                "billingPatientMrn": billing_patient_mrn,
                "appointmentDateLocal": appointment_date,
                "appointmentSessionId": appointment_session_id,
                "appointmentSlotStartsAtUtc": appointment_slot_starts_at_utc,
                "appointmentPatientId": appointment_patient_id,
                "appointmentPatientFamilyName": appointment_patient_family_name,
                "appointmentManagementCancelDateLocal": cancellation_session_date,
                "appointmentManagementCancelPatientId": cancellation_ui_patient_id,
                "appointmentManagementCancelAppointmentId": cancellation_ui_appointment_id,
                "appointmentManagementCancelPatientFamilyName": cancellation_ui_family_name,
                "ipdUiQueueEntryId": ipd_ui_queue_entry_id,
                "ipdUiQueueTokenNumber": ipd_ui_queue_token_number,
                "ipdUiQueueDateLocal": ipd_ui_queue_date_local,
                "ipdUiPatientFamilyName": ipd_ui_patient_family_name,
                "clinicalStaffProfileId": clinical_staff_profile_id,
                "clinicalAppointmentPatientId": clinical_preview_patient_id,
                "clinicalAppointmentPatientFamilyName": clinical_preview_family_name,
                "clinicianGovernanceStaffId": clinician_staff_id,
                "clinicianGovernanceStaffCode": clinician_staff["staffCode"],
                "clinicianGovernanceTargetIdentityId": clinician_governance_target_identity_id,
                "clinicianGovernanceRoleCode": clinician_governance_role_code,
                "clinicianGovernanceValidFrom": today.isoformat(),
                "clinicianGovernanceValidUntil": clinician_until,
                # The first encounter is closed before this manifest is written;
                # expose the second, active queue item as the browser's current work.
                "clinicalQueueEntryId": clinical_history_queue_entry_id,
                "clinicalQueueTokenNumber": clinical_history_queue_token_number,
                "clinicalQueueDateLocal": clinical_history_queue_date_local,
                "clinicalPatientFamilyName": clinical_patient_family_name,
                "clinicalPatientId": clinical_patient_id,
                "clinicalHistoryEncounterId": clinical_encounter_id,
                "prescriptionQueueEntryId": prescription_queue_id,
                "prescriptionQueueTokenNumber": prescription_walk_in.get("tokenNumber"),
                "prescriptionQueueDateLocal": prescription_walk_in.get("queueDateLocal"),
                "prescriptionPatientFamilyName": prescription_patient_payload["familyName"],
                "prescriptionCatalogueCode": catalogue_code,
            }
        ),
        encoding="utf-8",
    )
    browser_user_path.chmod(0o600)

    print(
        "Prepared the separate appointment-management cancellation fixture for "
        f"hospital-local date {cancellation_session_date}."
    )
    browser_manifest = json.loads(browser_user_path.read_text(encoding="utf-8"))
    required_browser_roles = {
        "platform",
        "shared",
        "facility-viewer",
        "facility-manager",
        "patient-registrar",
        "clinical-user",
        "ipd-coordinator",
        "vendor-manager",
    }
    configured_browser_roles = browser_manifest.get("users", {})
    if not required_browser_roles.issubset(configured_browser_roles):
        raise AssertionError(
            "The ephemeral browser credential manifest is missing one or more persisted-role identities."
        )
    for role_name in required_browser_roles:
        role_credentials = configured_browser_roles[role_name]
        if not role_credentials.get("username") or not role_credentials.get("password"):
            raise AssertionError(f"The ephemeral browser identity for {role_name} is incomplete.")
    if not all(
        browser_manifest.get(name)
        for name in ("tenantAId", "tenantBId", "hospitalAId", "hospitalBId", "departmentAId")
    ):
        raise AssertionError("The ephemeral browser manifest is missing its synthetic tenant or organization IDs.")
    if not browser_manifest.get("clinicalStaffProfileId"):
        raise AssertionError("The ephemeral browser manifest is missing the linked ClinicalUser staff profile ID.")

    required_opd_fixture_fields = (
        "queueEntryId",
        "queueTokenNumber",
        "queueDateLocal",
        "patientFamilyName",
        "billingInvoiceNumber",
        "billingReceiptNumber",
        "billingPatientName",
        "billingPatientMrn",
        "appointmentDateLocal",
        "appointmentSessionId",
        "appointmentSlotStartsAtUtc",
        "appointmentPatientId",
        "appointmentPatientFamilyName",
        "appointmentManagementCancelDateLocal",
        "appointmentManagementCancelPatientId",
        "appointmentManagementCancelAppointmentId",
        "appointmentManagementCancelPatientFamilyName",
        "clinicalQueueEntryId",
        "clinicalQueueTokenNumber",
        "clinicalQueueDateLocal",
        "clinicalPatientFamilyName",
        "clinicalPatientId",
        "clinicalHistoryEncounterId",
        "clinicalAppointmentPatientId",
        "clinicalAppointmentPatientFamilyName",
        "prescriptionQueueEntryId",
        "prescriptionQueueTokenNumber",
        "prescriptionQueueDateLocal",
        "prescriptionPatientFamilyName",
        "prescriptionCatalogueCode",
    )
    if not all(browser_manifest.get(name) for name in required_opd_fixture_fields):
        raise AssertionError("The ephemeral browser manifest is missing its synthetic in-progress OPD queue fixture.")

    required_clinician_governance_fields = (
        "clinicianGovernanceStaffId",
        "clinicianGovernanceStaffCode",
        "clinicianGovernanceTargetIdentityId",
        "clinicianGovernanceRoleCode",
        "clinicianGovernanceValidFrom",
        "clinicianGovernanceValidUntil",
    )
    if not all(browser_manifest.get(name) for name in required_clinician_governance_fields):
        raise AssertionError("The ephemeral browser manifest is missing the clinician governance workflow fixture.")

    required_ipd_ui_fixture_fields = (
        "ipdUiQueueEntryId",
        "ipdUiQueueTokenNumber",
        "ipdUiQueueDateLocal",
        "ipdUiPatientFamilyName",
    )
    if not all(browser_manifest.get(name) for name in required_ipd_ui_fixture_fields):
        raise AssertionError("The ephemeral browser manifest is missing the isolated signed IPD UI fixture.")
    if "ipd-coordinator" not in configured_browser_roles:
        raise AssertionError("The ephemeral browser manifest is missing the separate Hospital admission coordinator.")

    print("Prepared persisted-role OIDC identities, synthetic OPD visits/invoices, and the explicitly scoped billing patient identity + ledger real-browser fixture.")

    # Verify ADR-022 ICD-10 / SNOMED-CT structured diagnosis endpoints with real Keycloak identities
    chart_diag_role = require_status(
        "HospitalAdmin creates Hospital A scoped clinical-chart diagnosis custom role",
        api.call(
            "POST",
            "/api/v1/tenant/roles",
            tokens["shared"],
            tenant_a,
            {
                "name": "CI Clinical Chart Diagnosis Manager",
                "description": "Synthetic-only ADR-022 structured diagnosis role.",
                "permissionCodes": ["clinical.chart.read", "clinical.chart.manage"],
                "reason": "Real-Keycloak ADR-022 structured diagnosis acceptance",
            },
        ),
        201,
    )
    chart_diag_assignment = require_status(
        "HospitalAdmin assigns clinical-chart diagnosis role to verified ClinicalUser in Hospital A",
        api.call(
            "POST",
            f"/api/v1/tenant/memberships/{role_memberships['ClinicalUser']}/role-assignments",
            tokens["shared"],
            tenant_a,
            {
                "roleCode": chart_diag_role["code"],
                "scopes": [{"scopeType": "Hospital", "hospitalId": hospital_a}],
                "reason": "Enable ADR-022 structured diagnosis API acceptance",
            },
        ),
        201,
    )
    diag_base_path = f"/api/v1/hospitals/{hospital_a}/clinical/patients/{clinical_patient_id}/chart/diagnoses"
    created_diag = require_status(
        "Verified ClinicalUser creates ICD-10 structured diagnosis",
        api.call(
            "POST",
            diag_base_path,
            tokens["clinical-user"],
            tenant_a,
            {
                "encounterId": clinical_encounter_id,
                "admissionId": None,
                "terminologySystem": "ICD-10",
                "code": "J18.9",
                "displayTerm": "Pneumonia, unspecified organism",
                "diagnosisRole": "Primary",
                "clinicalStatus": "Confirmed",
            },
        ),
        201,
    )
    listed_diags = require_status(
        "Verified ClinicalUser lists structured diagnoses",
        api.call("GET", diag_base_path, tokens["clinical-user"], tenant_a),
        200,
    )
    if not any(item.get("id") == created_diag.get("id") and item.get("code") == "J18.9" for item in listed_diags):
        raise AssertionError("Created ICD-10 structured diagnosis was not returned by GET /chart/diagnoses.")
    corrected_diag = require_status(
        "Verified ClinicalUser appends SNOMED-CT diagnosis correction",
        api.call(
            "POST",
            f"{diag_base_path}/{created_diag['id']}/correct",
            tokens["clinical-user"],
            tenant_a,
            {
                "terminologySystem": "SNOMED-CT",
                "code": "233604007",
                "displayTerm": "Pneumonia",
                "diagnosisRole": "Primary",
                "clinicalStatus": "Confirmed",
                "correctionReason": "Refined with SNOMED-CT concept",
            },
        ),
        201,
    )
    if corrected_diag.get("amendsDiagnosisId") != created_diag.get("id"):
        raise AssertionError("Corrected structured diagnosis did not preserve AmendsDiagnosisId.")
    require_status(
        "FacilityViewer is denied structured diagnosis read",
        api.call("GET", diag_base_path, tokens["facility-viewer"], tenant_a),
        403,
    )
    cross_hosp_status, _, _ = api.call(
        "POST",
        f"/api/v1/hospitals/{hospital_b}/clinical/patients/{clinical_patient_id}/chart/diagnoses",
        tokens["clinical-user"],
        tenant_a,
        {
            "encounterId": None,
            "admissionId": None,
            "terminologySystem": "ICD-10",
            "code": "J06.9",
            "displayTerm": "Acute upper respiratory infection",
            "diagnosisRole": "Primary",
            "clinicalStatus": "Provisional",
        },
    )
    if cross_hosp_status not in (403, 404):
        raise AssertionError(
            f"ClinicalUser cross-hospital structured diagnosis write on Hospital B: expected 403 or 404, received {cross_hosp_status}"
        )
    # Verify #200 IPD governed delegation: bed-board/reserve are delegable by HospitalAdmin while admission/bed-transfer remain SOP-gated (403)
    require_status(
        "HospitalAdmin can configure an explicit governed IPD bed-board role (#200)",
        api.call(
            "POST",
            "/api/v1/tenant/roles",
            tokens["shared"],
            tenant_a,
            {
                "name": "CI Governed IPD Bed Board Role",
                "description": "Verifies #200 IPD bed-board permissions are delegable under explicit hospital governance.",
                "permissionCodes": ["inpatient.bed.board.read", "inpatient.bed.reserve"],
                "reason": "Real-Keycloak #200 IPD governed delegation verification",
            },
        ),
        201,
    )
    require_status(
        "HospitalAdmin still cannot delegate SOP-gated inpatient.admit without #200 operational approval",
        api.call(
            "POST",
            "/api/v1/tenant/roles",
            tokens["shared"],
            tenant_a,
            {
                "name": "CI Blocked IPD Admit Role",
                "description": "Verifies inpatient.admit remains denied until #200 SOP approval.",
                "permissionCodes": ["inpatient.read", "inpatient.admit"],
                "reason": "Real-Keycloak #200 IPD SOP gate verification",
            },
        ),
        403,
    )
    require_status(
        "Revoke temporary clinical-chart diagnosis assignment after API acceptance",
        api.call(
            "POST",
            f"/api/v1/tenant/memberships/{role_memberships['ClinicalUser']}/role-assignments/{chart_diag_assignment['id']}/revoke",
            tokens["shared"],
            tenant_a,
            {"reason": "Restore ClinicalUser baseline before Playwright browser suite"},
        ),
        200,
    )
    print("Verified real-Keycloak ADR-022 ICD-10/SNOMED-CT structured diagnoses, append-only correction, cross-hospital isolation, and #200 IPD governed delegation.")

    # Explicit Wave 1-4 real-Keycloak least-privilege and activation-gate boundary verification
    for label, method, path, payload in [
        ("Wave 1 Pharmacy inventory/dispensing", "GET", f"/api/v1/hospitals/{hospital_a}/pharmacy/inventory/lots", None),
        ("Wave 1 Procurement POs", "GET", f"/api/v1/hospitals/{hospital_a}/procurement/purchase-orders", None),
        ("Wave 1 Billing deposits", "GET", f"/api/v1/hospitals/{hospital_a}/billing/patients/{clinical_patient_id}/deposit", None),
        ("Wave 1 IPD bed occupancy", "GET", f"/api/v1/hospitals/{hospital_a}/inpatient/beds/occupancy", None),
        ("Wave 1 Nursing census", "GET", f"/api/v1/hospitals/{hospital_a}/nursing/census", None),
        ("Wave 2 Security break-glass", "GET", "/api/v1/governance/break-glass", None),
        ("Wave 2 Privacy DSRs", "GET", "/api/v1/governance/data-subject-requests", None),
        ("Wave 3 Insurance claims", "GET", f"/api/v1/hospitals/{hospital_a}/insurance/claims", None),
        ("Wave 3 Accounting journals", "GET", f"/api/v1/hospitals/{hospital_a}/accounting/journals", None),
        ("Wave 3 Quality indicators", "GET", f"/api/v1/hospitals/{hospital_a}/quality/indicators", None),
        ("Wave 3 Analytics KPIs", "GET", f"/api/v1/hospitals/{hospital_a}/analytics/kpis", None),
        ("Wave 3 Document templates", "GET", "/api/v1/platform-ops/templates", None),
        ("Wave 4 Waitlist", "GET", f"/api/v1/hospitals/{hospital_a}/appointments/waitlist", None),
    ]:
        require_status(
            f"FacilityViewer denied {label}",
            api.call(method, path, tokens["facility-viewer"], tenant_a, payload),
            403,
        )

    for gate_label, gate_path, gate_payload in [
        ("M22 HR roster", f"/api/v1/hospitals/{hospital_a}/hr/roster", {"staffSubject": "s1", "shiftCode": "DAY", "shiftDate": today.isoformat()}),
        ("M23 Portal link", f"/api/v1/hospitals/{hospital_a}/portal/link-requests", {"patientId": clinical_patient_id, "channel": "App"}),
        ("M38 AI assist", f"/api/v1/hospitals/{hospital_a}/ai/suggestions", {"patientId": clinical_patient_id, "category": "Summary", "suggestionText": "Draft"}),
        ("M39 IoT reading", f"/api/v1/hospitals/{hospital_a}/iot/readings", {"deviceCode": "DEV-1", "metricCode": "HR", "value": "72", "unit": "bpm"}),
    ]:
        gate_status, _, _ = api.call("POST", gate_path, tokens["shared"], tenant_a, gate_payload)
        if gate_status not in (403, 409):
            raise AssertionError(f"Expected 403/409 for gated {gate_label}, received {gate_status}")
    print("Verified Wave 1-4 least-privilege 403 denials and M22/M23/M38/M39 activation-gate blocks.")

    print("Verified real Keycloak-issued tokens against HeapCare.Api issuer/audience validation.")
    print("Verified real Keycloak-issued identities for all five persisted tenant roles and server-derived role permissions.")
    print("Verified hospital data isolation, cross-tenant membership mutation denial, and membership revocation/reactivation.")
    print("Verified FacilityViewer and ClinicalUser/FacilityManager patient-search denials and PatientRegistrar patient-search access.")
    print("Verified persisted custom-role creation, exact grants, immediate permission changes, safe deactivation/reactivation and delegated-grant denial.")
    print("Verified all persisted tenant roles and PlatformOperator remain denied every IPD route until role permissions are approved.")
    print("No real patient or billing data was created.")


def main() -> None:
    run()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Do not print request headers, credentials, refresh/access tokens or secrets.
        print(f"AUTHENTICATED TENANCY ACCEPTANCE FAILED: {error}", file=__import__("sys").stderr)
        raise SystemExit(1)
