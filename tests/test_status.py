import os
import unittest

os.environ["TESTING"] = "true"

from app.status import HOST_GATEWAY_URL, PROMETHEUS_URLS, PUBLIC_URL, _ram_users, build_status, clamp_percent


class StatusHelperTestCase(unittest.TestCase):
    def test_clamp_percent_bounds(self):
        assert clamp_percent(-4) == 0
        assert clamp_percent(140) == 100
        assert clamp_percent("83.26") == 83
        assert clamp_percent("NaN") == 0
        assert clamp_percent(None) == 0

    def test_ram_users_are_ranked(self):
        total = 1000 * 1024 ** 2
        users = _ram_users(
            [
                ("mysql", 120 * 1024 ** 2),
                ("prometheus-grafana-1", 400 * 1024 ** 2),
                ("myportfolio", 30 * 1024 ** 2),
            ],
            total,
        )
        assert [user["name"] for user in users] == ["Grafana", "MySQL", "Portfolio"]
        assert users[0]["text"] == "400M"
        assert users[0]["share"] == 40

    def test_build_status_ok(self):
        services = [
            {"name": "Prometheus", "job": "prometheus", "health": "up"},
            {"name": "cAdvisor", "job": "cadvisor", "health": "up"},
            {"name": "Node", "job": "node-exporter", "health": "up"},
        ]
        total = int(1.7 * 1024 ** 3)
        used = int(0.41 * total)
        ram_users = _ram_users([("prometheus-grafana-1", 400 * 1024 ** 2)], total)
        payload = build_status(4.09, 41.2, 45.1, services, ram_users, used, total)
        assert payload["level"] == "ok"
        assert payload["targets_up"] == 3
        assert payload["ram_users"][0]["name"] == "Grafana"
        assert payload["memory_label"].startswith("Host RAM")
        assert "3/3 up" in payload["status"]

    def test_build_status_degraded_when_target_down(self):
        services = [
            {"name": "Prometheus", "job": "prometheus", "health": "down"},
            {"name": "cAdvisor", "job": "cadvisor", "health": "up"},
            {"name": "Node", "job": "node-exporter", "health": "up"},
        ]
        payload = build_status(8, 50, 40, services, [], 1, 2)
        assert payload["level"] == "degraded"
        assert payload["targets_up"] == 2
        assert payload["status"].endswith("2/3 up")

    def test_build_status_down_without_targets(self):
        payload = build_status(0, 0, 0, [])
        assert payload["level"] == "down"
        assert payload["ram_users"] == []
        assert payload["status"] == "Prometheus unreachable"

    def test_prometheus_urls_prefer_host_gateway(self):
        assert PROMETHEUS_URLS[0] == HOST_GATEWAY_URL
        assert PROMETHEUS_URLS[1] == PUBLIC_URL
