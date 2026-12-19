#!/usr/bin/env bash
set -Eeuo pipefail

repository_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$repository_root"

if [[ ! -f local/.env ]]; then
  echo "Missing local/.env. Run local/Start HeapCare.command first." >&2
  exit 1
fi

compose=(docker compose --env-file local/.env -f local/docker-compose.yml -f local/docker-compose.observability.yml)
curl_local() { curl --fail --silent --show-error --connect-timeout 5 --max-time 20 "$@"; }

echo "Checking required application and observability containers..."
running_services=$("${compose[@]}" ps --services --status running)
for service in postgres keycloak api web otel-collector jaeger prometheus elasticsearch kibana; do
  if ! grep -Fxq "$service" <<<"$running_services"; then
    echo "Required service '$service' is not running." >&2
    "${compose[@]}" ps
    exit 1
  fi
  printf '  ✓ %s is running\n' "$service"
done

echo "Checking PostgreSQL readiness..."
"${compose[@]}" exec -T postgres pg_isready -U compilecare -d compilecare >/dev/null
echo "  ✓ PostgreSQL accepts local readiness probes"

echo "Checking IPD admission and bed-placement schema migrations..."
ipd_schema_sql=$(cat <<'SQL'
SELECT
    (to_regclass('public.inpatient_admissions') IS NOT NULL)::int +
    (to_regclass('public.inpatient_bed_placements') IS NOT NULL)::int +
    (EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'CK_inpatient_admissions_status' AND conrelid = 'public.inpatient_admissions'::regclass))::int +
    (EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'CK_inpatient_admissions_lifecycle' AND conrelid = 'public.inpatient_admissions'::regclass))::int +
    (EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'CK_inpatient_bed_placements_time_range' AND conrelid = 'public.inpatient_bed_placements'::regclass))::int +
    (EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'AK_inpatient_admissions_TenantId_HospitalId_Id' AND conrelid = 'public.inpatient_admissions'::regclass))::int +
    (EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'FK_inpatient_admissions_hospital_patient_registrations' AND conrelid = 'public.inpatient_admissions'::regclass))::int +
    (EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'FK_inpatient_bed_placements_admissions' AND conrelid = 'public.inpatient_bed_placements'::regclass))::int +
    (EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'FK_inpatient_bed_placements_hospitals' AND conrelid = 'public.inpatient_bed_placements'::regclass))::int +
    (EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'FK_inpatient_bed_placements_departments' AND conrelid = 'public.inpatient_bed_placements'::regclass))::int +
    (EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'FK_inpatient_bed_placements_wards' AND conrelid = 'public.inpatient_bed_placements'::regclass))::int +
    (EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'FK_inpatient_bed_placements_rooms' AND conrelid = 'public.inpatient_bed_placements'::regclass))::int +
    (EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'FK_inpatient_bed_placements_beds' AND conrelid = 'public.inpatient_bed_placements'::regclass))::int +
    (EXISTS (SELECT 1 FROM pg_class c JOIN pg_index i ON i.indexrelid = c.oid JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relname = 'IX_inpatient_admissions_TenantId_HospitalId_PatientId' AND i.indisunique))::int +
    (EXISTS (SELECT 1 FROM pg_class c JOIN pg_index i ON i.indexrelid = c.oid JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relname = 'IX_inpatient_bed_placements_TenantId_AdmissionId' AND i.indisunique))::int +
    (EXISTS (SELECT 1 FROM pg_class c JOIN pg_index i ON i.indexrelid = c.oid JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relname = 'IX_inpatient_bed_placements_TenantId_BedId' AND i.indisunique))::int;
SQL
)
ipd_schema_object_count=$("${compose[@]}" exec -T postgres sh -ec \
  'PGPASSWORD="$POSTGRES_PASSWORD" psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atqc "$1"' \
  sh "$ipd_schema_sql")
if [[ "$ipd_schema_object_count" != "16" ]]; then
  echo "IPD schema verification found ${ipd_schema_object_count:-no result}/16 required tables, constraints and unique indexes." >&2
  exit 1
fi
echo "  ✓ IPD tables, hospital-registration/facility constraints and active occupancy indexes are present"

echo "Checking Web and API..."
curl_local http://localhost:8080/ >/dev/null
web_headers=$(curl --fail --silent --show-error --head http://localhost:8080/)
for expected in \
  "Content-Security-Policy: default-src 'self';" \
  "connect-src 'self' http://localhost:8081 http://keycloak.localhost:8082;" \
  "frame-src 'self' http://keycloak.localhost:8082;"; do
  if ! grep -Fqi "$expected" <<<"$web_headers"; then
    echo "Missing or incorrect Web CSP response directive: $expected" >&2
    echo "$web_headers" >&2
    exit 1
  fi
done
if grep -Fqi "connect-src 'self' *" <<<"$web_headers"; then
  echo "Wildcard CSP connect-src is not permitted." >&2
  exit 1
fi
echo "  ✓ Web enforces the configured CSP for local API and Keycloak origins"
api_response=$(curl_local http://localhost:8081/)
python3 -c 'import json,sys; data=json.load(sys.stdin); assert data.get("service") == "HeapCare.Api" and data.get("status") == "ready", "Unexpected API readiness payload"' <<<"$api_response"
curl_local http://localhost:8081/openapi/v1.json >/dev/null
echo "  ✓ Web, API readiness and Development OpenAPI respond"

echo "Checking Keycloak OIDC discovery..."
oidc_response=$(curl_local http://keycloak.localhost:8082/realms/compilecare/.well-known/openid-configuration)
python3 -c 'import json,sys; data=json.load(sys.stdin); expected="http://keycloak.localhost:8082/realms/compilecare"; actual=data.get("issuer"); assert actual == expected, f"Unexpected OIDC issuer: {actual!r}"; assert data.get("authorization_endpoint") and data.get("token_endpoint") and data.get("jwks_uri"), "OIDC discovery document is incomplete"' <<<"$oidc_response"
echo "  ✓ Keycloak issuer and OIDC discovery endpoints match"

echo "Checking observability backends..."
curl_local http://localhost:9090/-/ready >/dev/null
curl_local http://localhost:16686/ >/dev/null
curl_local http://localhost:9200/_cluster/health >/dev/null
curl_local http://localhost:8889/metrics >/dev/null
echo "  ✓ Prometheus, Jaeger, Elasticsearch and Collector metrics endpoint respond"

echo "Provisioning the HeapCare Logs Kibana data view (waits for Kibana readiness)..."
python3 local/scripts/provision-kibana-data-view.py --base-url http://localhost:5601
curl_local http://localhost:5601/api/status >/dev/null
echo "  ✓ Kibana is ready and data view heapcare-logs-* is provisioned"

echo "Checking API metrics endpoint..."
curl_local http://localhost:8081/metrics >/dev/null
echo "  ✓ API Prometheus metrics endpoint responds"

echo "Checking API-to-Collector-to-Jaeger and Elasticsearch trace/log correlation end to end..."
python3 - <<'PY'
import json
import time
import urllib.error
import urllib.request
import uuid

API = "http://localhost:8081"
JAEGER = "http://localhost:16686"
ELASTICSEARCH = "http://localhost:9200"
COLLECTOR_METRICS = "http://localhost:8889/metrics"


def get(url):
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return response.read().decode("utf-8"), response.headers


def post_json(url, payload):
    encoded = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=encoded,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode("utf-8"))


def traced_get(path, trace_id, parent_span_id, correlation_id):
    headers = {
        "Accept": "application/json",
        "traceparent": f"00-{trace_id}-{parent_span_id}-01",
        "X-Correlation-ID": correlation_id,
    }
    request = urllib.request.Request(API + path, headers=headers)
    with urllib.request.urlopen(request, timeout=20) as response:
        status = response.status
        body = response.read().decode("utf-8")
        returned_correlation = response.headers.get("X-Correlation-ID")

    if returned_correlation != correlation_id:
        raise RuntimeError(
            f"Correlation ID was not preserved for {path}: "
            f"expected {correlation_id!r}, received {returned_correlation!r}"
        )
    return status, body


def get_trace_spans(
    trace_id,
    timeout_seconds=120,
    expected_parent_id=None,
    require_database_child=False,
):
    deadline = time.monotonic() + timeout_seconds
    last_result = {}
    last_spans = []
    while time.monotonic() < deadline:
        try:
            body, _ = get(f"{JAEGER}/api/v3/traces/{trace_id}")
            response = json.loads(body)
            last_result = response.get("result", {})
            resource_spans = last_result.get("resourceSpans", [])
            spans = []

            for resource_span in resource_spans:
                resource = resource_span.get("resource", {})
                resource_attributes = {
                    item.get("key"): item.get("value", {}).get("stringValue")
                    for item in resource.get("attributes", [])
                }
                service_name = resource_attributes.get("service.name", "")

                scope_spans = resource_span.get("scopeSpans")
                if scope_spans is None:
                    scope_spans = resource_span.get("instrumentationLibrarySpans", [])

                for scope_span in scope_spans:
                    scope = scope_span.get("scope") or scope_span.get("instrumentationLibrary") or {}
                    scope_name = scope.get("name", "")
                    for span in scope_span.get("spans", []):
                        if span.get("traceId", "").lower() == trace_id.lower():
                            spans.append({
                                "span": span,
                                "serviceName": service_name,
                                "scopeName": scope_name,
                            })

            last_spans = spans
            if spans:
                if expected_parent_id is None:
                    return spans

                # Jaeger can expose spans from one trace in separate batches.
                # Do not stop polling when the first child arrives: wait until
                # the API server span carrying the caller's supplied traceparent
                # is queryable too.
                server_spans = [
                    entry for entry in spans
                    if parent_span_id(entry) == expected_parent_id.lower()
                    and entry["serviceName"] == "HeapCare.Api"
                ]
                if server_spans:
                    if not require_database_child:
                        return spans

                    # /health/ready must also contain its Npgsql/PostgreSQL
                    # child before the trace is considered complete.
                    spans_by_id = {span_id(entry): entry for entry in spans}
                    for server_entry in server_spans:
                        server_id = span_id(server_entry)
                        for entry in spans:
                            span = entry["span"]
                            name = span.get("name", "").lower()
                            scope_name = entry.get("scopeName", "").lower()
                            attributes_text = attributes_as_text(span)
                            database_signal = (
                                "npgsql" in scope_name
                                or "postgresql" in attributes_text
                                or "db.system=postgresql" in attributes_text
                                or name.startswith("connect ")
                                or name.startswith("postgresql")
                            )
                            if database_signal and is_descendant_of(entry, server_id, spans_by_id):
                                return spans
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            pass
        time.sleep(2)

    if expected_parent_id is not None:
        raise RuntimeError(
            f"Trace {trace_id} did not expose the expected HeapCare.Api server span "
            f"with parent {expected_parent_id!r} and required database child={require_database_child}. "
            f"Observed spans: {[(entry['span'].get('name'), span_id(entry), parent_span_id(entry), entry.get('scopeName')) for entry in last_spans]!r}"
        )

    raise RuntimeError(
        f"Trace {trace_id} did not become queryable in Jaeger. "
        f"Last result keys: {list(last_result.keys())!r}"
    )


def scalar_values(node, wanted_key):
    values = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key.lower() == wanted_key.lower() and isinstance(value, (str, int, float, bool)):
                values.append(str(value))
            values.extend(scalar_values(value, wanted_key))
    elif isinstance(node, list):
        for value in node:
            values.extend(scalar_values(value, wanted_key))
    return values


def contains_scalar(node, expected):
    if isinstance(node, dict):
        return any(contains_scalar(value, expected) for value in node.values())
    if isinstance(node, list):
        return any(contains_scalar(value, expected) for value in node)
    return isinstance(node, str) and expected in node


def latest_elasticsearch_documents():
    query = {
        "size": 1000,
        "track_total_hits": True,
        "sort": [{"@timestamp": {"order": "desc", "unmapped_type": "date"}}],
        "query": {"match_all": {}},
    }
    response = post_json(f"{ELASTICSEARCH}/heapcare-logs-*/_search", query)
    return response.get("hits", {}).get("hits", [])


def find_correlated_log(trace_id, correlation_id, expected_message, timeout_seconds=120):
    deadline = time.monotonic() + timeout_seconds
    last_hit_count = 0
    while time.monotonic() < deadline:
        try:
            hits = latest_elasticsearch_documents()
            last_hit_count = len(hits)
            for hit in hits:
                source = hit.get("_source", {})
                trace_values = scalar_values(source, "TraceId")
                correlation_values = scalar_values(source, "CorrelationId")
                if (
                    trace_id.lower() in [value.lower() for value in trace_values]
                    and correlation_id.lower() in [value.lower() for value in correlation_values]
                    and contains_scalar(source, expected_message)
                ):
                    span_values = scalar_values(source, "SpanId")
                    if not span_values:
                        raise RuntimeError(
                            "Elasticsearch returned the correlated API log, but it had no SpanId property. "
                            f"Source keys: {list(source.keys())!r}"
                        )
                    return source, span_values[0].lower()
        except urllib.error.HTTPError as error:
            if error.code not in (404, 503):
                raise
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            pass
        time.sleep(2)

    raise RuntimeError(
        "The synthetic API log was not found in Elasticsearch with the expected TraceId and "
        f"CorrelationId after {timeout_seconds}s. Inspected {last_hit_count} recent log documents."
    )


def span_id(span_entry):
    return span_entry["span"].get("spanId", "").lower()


def parent_span_id(span_entry):
    return span_entry["span"].get("parentSpanId", "").lower()


def attributes_as_text(span):
    values = []
    for attribute in span.get("attributes", []):
        value = attribute.get("value", {})
        scalar = next(iter(value.values()), "")
        values.append(f"{attribute.get('key', '')}={scalar}")
    return " ".join(values).lower()


def is_descendant_of(span_entry, ancestor_id, spans_by_id):
    current_parent = parent_span_id(span_entry)
    visited = set()
    while current_parent and current_parent not in visited:
        if current_parent == ancestor_id.lower():
            return True
        visited.add(current_parent)
        parent = spans_by_id.get(current_parent)
        if parent is None:
            return False
        current_parent = parent_span_id(parent)
    return False


# A unique W3C trace context is supplied by the verifier. The endpoint logs
# only a fixed message; the correlation value is a synthetic, non-patient key.
trace_id = uuid.uuid4().hex
parent_id = uuid.uuid4().hex[:16]
correlation_id = "heapcare-m36-probe-" + uuid.uuid4().hex[:12]
expected_message = "HeapCare synthetic trace/log correlation probe completed"
probe_status, _ = traced_get(
    "/__diagnostics/trace-log",
    trace_id,
    parent_id,
    correlation_id,
)
if probe_status != 204:
    raise RuntimeError(f"Trace/log diagnostic endpoint returned HTTP {probe_status}, expected 204.")

trace_spans = get_trace_spans(trace_id, expected_parent_id=parent_id)
matching_server_spans = [
    entry for entry in trace_spans
    if parent_span_id(entry) == parent_id.lower()
    and entry["serviceName"] == "HeapCare.Api"
]
if not matching_server_spans:
    raise RuntimeError(
        "Jaeger did not return the HeapCare.Api server span with the supplied traceparent parent ID. "
        f"Spans: {[(entry['span'].get('name'), span_id(entry), parent_span_id(entry)) for entry in trace_spans]!r}"
    )

log_source, log_span_id = find_correlated_log(
    trace_id,
    correlation_id,
    expected_message,
)
matching_jaeger_span = next(
    (entry for entry in trace_spans if span_id(entry) == log_span_id),
    None,
)
if matching_jaeger_span is None:
    raise RuntimeError(
        "The Elasticsearch log SpanId does not match any span in the corresponding Jaeger trace. "
        f"Elasticsearch SpanId={log_span_id!r}; Jaeger span IDs={[span_id(entry) for entry in trace_spans]!r}"
    )
if parent_span_id(matching_jaeger_span) != parent_id.lower():
    raise RuntimeError(
        "The matched Jaeger span is not the server span created from the supplied traceparent."
    )
if not contains_scalar(log_source, correlation_id):
    raise RuntimeError("The matching Elasticsearch event did not retain the synthetic CorrelationId.")

# Use a separate synthetic trace for /health/ready. Its registered DatabaseHealthCheck
# calls Npgsql.CanConnectAsync, so the trace must contain an Npgsql/PostgreSQL child span.
db_trace_id = uuid.uuid4().hex
db_parent_id = uuid.uuid4().hex[:16]
db_correlation_id = "heapcare-m36-db-" + uuid.uuid4().hex[:12]
db_status, db_body = traced_get(
    "/health/ready",
    db_trace_id,
    db_parent_id,
    db_correlation_id,
)
if db_status >= 500:
    raise RuntimeError(f"Database readiness probe failed: HTTP {db_status}")
db_health = json.loads(db_body)
if db_health.get("status") != "Healthy":
    raise RuntimeError(f"Database health check was not Healthy: {db_health!r}")

db_trace_spans = get_trace_spans(
    db_trace_id,
    expected_parent_id=db_parent_id,
    require_database_child=True,
)
db_server_spans = [
    entry for entry in db_trace_spans
    if parent_span_id(entry) == db_parent_id.lower()
    and entry["serviceName"] == "HeapCare.Api"
]
if not db_server_spans:
    raise RuntimeError("Jaeger did not return the /health/ready server span with the expected parent context.")

db_span_map = {span_id(entry): entry for entry in db_trace_spans}
health_server_span_id = span_id(db_server_spans[0])
database_children = []
for entry in db_trace_spans:
    span = entry["span"]
    name = span.get("name", "").lower()
    scope_name = entry.get("scopeName", "").lower()
    attributes_text = attributes_as_text(span)
    database_signal = (
        "npgsql" in scope_name
        or "postgresql" in attributes_text
        or "db.system=postgresql" in attributes_text
        or name.startswith("connect ")
        or name.startswith("postgresql")
    )
    if database_signal and is_descendant_of(entry, health_server_span_id, db_span_map):
        database_children.append(entry)

if not database_children:
    raise RuntimeError(
        "The /health/ready Jaeger trace did not contain an Npgsql/PostgreSQL span descended from its API server span. "
        f"Spans: {[(entry.get('scopeName'), entry['span'].get('name'), span_id(entry), parent_span_id(entry)) for entry in db_trace_spans]!r}"
    )

# Require an API HTTP metric at the Collector's Prometheus exporter. This
# distinguishes OTLP -> Collector -> Prometheus from the existing direct API scrape.
metric_deadline = time.monotonic() + 90
metric_excerpt = ""
while time.monotonic() < metric_deadline:
    try:
        metric_excerpt, _ = get(COLLECTOR_METRICS)
        if "http_server_request_duration" in metric_excerpt:
            break
    except (urllib.error.URLError, TimeoutError):
        pass
    time.sleep(2)
else:
    raise RuntimeError("No ASP.NET Core request-duration metric reached the Collector Prometheus exporter.")

print("Verified the same synthetic API TraceId/SpanId in Jaeger and the matching Elasticsearch log event.")
print("Verified the independent X-Correlation-ID is retained in that log event.")
print("Verified /health/ready has an Npgsql/PostgreSQL child span in the same Jaeger trace.")
print("Verified ASP.NET Core request metrics arrive through the OTLP Collector.")
PY
echo "  ✓ API trace/log correlation, Npgsql child spans and Collector-fed API metrics verified"

echo
echo "HeapCare full local infrastructure smoke checks passed."
echo "Still required: browser sign-in, persisted tenant/RBAC checks, patient workflows, UI visual review, background-worker/message traceparent propagation, production security and retention acceptance."
echo "Use synthetic records only. These checks do not certify production readiness."
