"""The n8n workflows and the compose stack that runs them stay consistent.

The workflows themselves were run end to end in n8n 2.49 against stand-ins for the service
and the alert topic (see docs/automation.md); these checks keep the files in step with
the service and compose.yaml.
"""

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / "n8n" / "workflows"
LOADS = WORKFLOWS / "pitwall-post-session-loads.json"
STUB = WORKFLOWS / "pitwall-debrief-stub.json"


def workflow(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def compose() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    return data


def nodes(flow: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {node["name"]: node for node in flow["nodes"]}


@pytest.mark.parametrize("path", [LOADS, STUB], ids=lambda p: p.name)
def test_every_connection_points_at_a_node(path: Path) -> None:
    flow = workflow(path)
    names = set(nodes(flow))

    assert len(names) == len(flow["nodes"])
    for source, outputs in flow["connections"].items():
        assert source in names
        for branch in outputs["main"]:
            assert {target["node"] for target in branch} <= names
    assert len({node["id"] for node in flow["nodes"]}) == len(flow["nodes"])


def test_compose_publishes_both_workflows_by_id() -> None:
    setup = " ".join(compose()["services"]["n8n-setup"]["command"])

    for path in (LOADS, STUB):
        assert f"--id={workflow(path)['id']}" in setup
    assert "import:workflow --separate --input=/workflows" in setup


def test_the_workflow_ticks_every_15_minutes_with_the_token() -> None:
    flow = nodes(workflow(LOADS))
    interval = flow["Every 15 minutes"]["parameters"]["rule"]["interval"][0]
    tick = flow["Scheduler tick"]

    assert interval == {"field": "minutes", "minutesInterval": 15}
    assert tick["parameters"]["url"] == "={{ $env.INGEST_URL }}/schedule/tick"
    assert tick["parameters"]["method"] == "POST"
    header = tick["parameters"]["headerParameters"]["parameters"][0]
    assert header == {"name": "Authorization", "value": "=Bearer {{ $env.INGEST_API_TOKEN }}"}
    assert tick["onError"] == "continueErrorOutput"
    for name in ("Scheduler tick", "Send alert", "Request debrief"):
        assert flow[name]["retryOnFail"] is True


def test_every_setting_the_workflows_read_is_passed_by_compose() -> None:
    used = set()
    for path in (LOADS, STUB):
        used |= set(re.findall(r"\$env\.([A-Z_]+)", path.read_text(encoding="utf-8")))
    n8n_env = compose()["services"]["n8n"]["environment"]

    assert used == {"INGEST_URL", "INGEST_API_TOKEN", "ALERT_URL", "DEBRIEF_URL"}
    assert used <= set(n8n_env)
    assert n8n_env["N8N_BLOCK_ENV_ACCESS_IN_NODE"] == "false"


def test_alerts_are_skipped_without_a_topic_and_outages_are_throttled() -> None:
    flow = nodes(workflow(LOADS))

    for name in ("Sessions given up", "Service down"):
        assert "if (!$env.ALERT_URL) return [];" in flow[name]["parameters"]["jsCode"]
    assert "6 * 3600 * 1000" in flow["Service down"]["parameters"]["jsCode"]
    assert "tick.debriefs" in flow["Races to debrief"]["parameters"]["jsCode"]


def test_the_debrief_stub_answers_on_the_default_url() -> None:
    hook = nodes(workflow(STUB))["Debrief requested"]["parameters"]
    default = compose()["services"]["n8n"]["environment"]["DEBRIEF_URL"]

    assert default.endswith(f"/webhook/{hook['path']}}}") or default.endswith(f"/webhook/{hook['path']}")
    assert hook["httpMethod"] == "POST"


def test_no_secret_is_written_in_a_workflow() -> None:
    for path in (LOADS, STUB):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"Bearer [A-Za-z0-9]", text)
        assert "ntfy.sh" not in text
        assert workflow(path)["active"] is False  # activation is done by n8n-setup


def test_the_stack_pins_images_and_keeps_ports_local() -> None:
    services = compose()["services"]

    assert re.fullmatch(r"n8nio/n8n:\d+\.\d+\.\d+", services["n8n"]["image"])
    assert services["n8n"]["image"] == services["n8n-setup"]["image"]
    assert services["n8n"]["ports"] == ["127.0.0.1:5678:5678"]
    assert services["ingest"]["ports"][0].startswith("127.0.0.1:")
    assert services["n8n"]["depends_on"]["n8n-setup"]["condition"] == "service_completed_successfully"
    assert "alembic upgrade head" in services["ingest"]["command"][-1]
