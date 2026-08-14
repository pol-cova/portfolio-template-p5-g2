import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

HOST_GATEWAY_URL = "http://host.docker.internal:9090"
PUBLIC_URL = "http://me.paulcontre.com:9090"
PROMETHEUS_URLS = (HOST_GATEWAY_URL, PUBLIC_URL)
CACHE_TTL_SECONDS = 10
QUERY_TIMEOUT_SECONDS = 3
RAM_USER_LIMIT = 4

QUERIES = {
    "cpu": '100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100)',
    "disk": '(1 - (node_filesystem_avail_bytes{mountpoint="/"} / node_filesystem_size_bytes{mountpoint="/"})) * 100',
    "memory_avail": "node_memory_MemAvailable_bytes",
    "memory_total": "node_memory_MemTotal_bytes",
}

CONTAINER_MEMORY_QUERY = 'sum by (name) (container_memory_working_set_bytes{name!=""})'

JOB_LABELS = {
    "prometheus": "Prometheus",
    "cadvisor": "cAdvisor",
    "node-exporter": "Node",
}

DEMO_SERVICES = [
    {"name": "Prometheus", "job": "prometheus", "health": "up"},
    {"name": "cAdvisor", "job": "cadvisor", "health": "up"},
    {"name": "Node", "job": "node-exporter", "health": "up"},
]

_FETCH_ERRORS = (urllib.error.URLError, OSError, ValueError, RuntimeError)
_cache = {"fetched_at": 0.0, "payload": None, "base_url": None}


def clamp_percent(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    if number != number:
        return 0
    return max(0, min(100, int(round(number))))


def _scalar(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _format_bytes(nbytes):
    nbytes = max(0.0, _scalar(nbytes))
    if nbytes >= 1024 ** 3:
        return f"{nbytes / (1024 ** 3):.1f}G"
    return f"{int(round(nbytes / (1024 ** 2)))}M"


def _memory_label(used_bytes, total_bytes):
    if total_bytes <= 0:
        return "Host RAM"
    return f"Host RAM {_format_bytes(used_bytes)}/{_format_bytes(total_bytes)}"


def _container_label(name):
    lowered = (name or "").lower()
    if "grafana" in lowered:
        return "Grafana"
    if "cadvisor" in lowered:
        return "cAdvisor"
    if "alertmanager" in lowered:
        return "Alertmanager"
    if "node-exporter" in lowered or "node_exporter" in lowered:
        return "Node"
    if "prometheus" in lowered:
        return "Prometheus"
    if "mysql" in lowered or "mariadb" in lowered:
        return "MySQL"
    if "nginx" in lowered:
        return "Nginx"
    if "portfolio" in lowered:
        return "Portfolio"
    return name or "unknown"


def _ram_users(rows, total_bytes):
    ranked = []
    for name, nbytes in rows:
        nbytes = max(0, int(_scalar(nbytes)))
        if nbytes <= 0:
            continue
        share = 0 if total_bytes <= 0 else clamp_percent(100.0 * nbytes / total_bytes)
        ranked.append(
            {
                "name": _container_label(name),
                "bytes": nbytes,
                "text": _format_bytes(nbytes),
                "share": share,
            }
        )
    ranked.sort(key=lambda item: item["bytes"], reverse=True)
    return [
        {"name": item["name"], "text": item["text"], "share": item["share"]}
        for item in ranked[:RAM_USER_LIMIT]
    ]


def build_status(cpu, memory, disk, services, ram_users=None, memory_used_bytes=0, memory_total_bytes=0):
    cpu = clamp_percent(cpu)
    memory = clamp_percent(memory)
    disk = clamp_percent(disk)
    services = [
        {
            "name": JOB_LABELS.get(service.get("job"), service.get("name") or "unknown"),
            "job": service.get("job") or "unknown",
            "health": "up" if service.get("health") == "up" else "down",
        }
        for service in (services or [])
    ]
    ram_users = list(ram_users or [])
    targets_total = len(services)
    targets_up = sum(1 for service in services if service["health"] == "up")
    memory_used_bytes = max(0, int(_scalar(memory_used_bytes)))
    memory_total_bytes = max(0, int(_scalar(memory_total_bytes)))
    memory_label = _memory_label(memory_used_bytes, memory_total_bytes)

    if targets_total <= 0:
        level = "down"
        status = "Prometheus unreachable"
    else:
        if targets_up < targets_total or memory >= 90 or disk >= 90:
            level = "degraded"
        else:
            level = "ok"
        status = (
            f"CPU {cpu}% · RAM {_format_bytes(memory_used_bytes)}/"
            f"{_format_bytes(memory_total_bytes)} · {targets_up}/{targets_total} up"
        )

    return {
        "level": level,
        "status": status,
        "cpu": cpu,
        "memory": memory,
        "memory_label": memory_label,
        "disk": disk,
        "ram_users": ram_users,
        "services": services,
        "targets_up": targets_up,
        "targets_total": targets_total,
    }


def _offline_status():
    return build_status(0, 0, 0, [])


def _demo_status():
    total = int(1.7 * 1024 ** 3)
    used = int(0.41 * total)
    ram_users = _ram_users(
        [
            ("prometheus-grafana-1", 400 * 1024 ** 2),
            ("mysql", 120 * 1024 ** 2),
            ("prometheus-prometheus-1", 100 * 1024 ** 2),
            ("myportfolio", 30 * 1024 ** 2),
        ],
        total,
    )
    return build_status(4, 41, 45, DEMO_SERVICES, ram_users, used, total)


def _prometheus_json(base_url, path, query=None):
    url = f"{base_url}{path}"
    if query:
        url = f"{url}?{urllib.parse.urlencode({'query': query})}"
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=QUERY_TIMEOUT_SECONDS) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if payload.get("status") != "success":
        raise RuntimeError("Prometheus request failed")
    return payload


def _query_result(base_url, query):
    return _prometheus_json(base_url, "/api/v1/query", query).get("data", {}).get("result") or []


def _prometheus_value(base_url, query):
    result = _query_result(base_url, query)
    if not result:
        return 0.0
    return _scalar(result[0].get("value", [None, 0])[1])


def _prometheus_vector(base_url, query):
    rows = []
    for sample in _query_result(base_url, query):
        name = (sample.get("metric") or {}).get("name") or ""
        rows.append((name, sample.get("value", [None, 0])[1]))
    return rows


def _prometheus_services(base_url):
    active = _prometheus_json(base_url, "/api/v1/targets").get("data", {}).get("activeTargets") or []
    services = []
    for target in active:
        job = (target.get("labels") or {}).get("job") or "unknown"
        services.append(
            {
                "name": JOB_LABELS.get(job, job),
                "job": job,
                "health": "up" if target.get("health") == "up" else "down",
            }
        )
    services.sort(key=lambda service: service["name"].lower())
    return services


def _fetch_from(base_url):
    values = {key: _prometheus_value(base_url, query) for key, query in QUERIES.items()}
    total = values["memory_total"]
    used = max(0.0, total - values["memory_avail"])
    memory = 0 if total <= 0 else (used / total) * 100
    ram_users = _ram_users(_prometheus_vector(base_url, CONTAINER_MEMORY_QUERY), total)
    return build_status(
        values["cpu"],
        memory,
        values["disk"],
        _prometheus_services(base_url),
        ram_users,
        used,
        total,
    )


def _fetch_live_status():
    urls = []
    if _cache["base_url"]:
        urls.append(_cache["base_url"])
    for url in PROMETHEUS_URLS:
        if url not in urls:
            urls.append(url)

    last_error = None
    for base_url in urls:
        try:
            payload = _fetch_from(base_url)
        except _FETCH_ERRORS as error:
            last_error = error
            continue
        _cache["base_url"] = base_url
        return payload
    raise last_error or RuntimeError("Prometheus unreachable")


def get_system_status():
    if os.environ.get("TESTING") == "true":
        return _demo_status()

    now = time.time()
    cached = _cache["payload"]
    if cached is not None and now - _cache["fetched_at"] < CACHE_TTL_SECONDS:
        return cached

    try:
        payload = _fetch_live_status()
    except _FETCH_ERRORS:
        _cache["base_url"] = None
        payload = _offline_status()

    _cache["fetched_at"] = now
    _cache["payload"] = payload
    return payload
