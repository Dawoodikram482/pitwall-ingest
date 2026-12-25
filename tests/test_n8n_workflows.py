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
DEBRIEF = WORKFLOWS / "pitwall-race-debrief.json"


def workflow(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def compose() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    return data


def nodes(flow: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {node["name"]: node for node in flow["nodes"]}


@pytest.mark.parametrize("path", [LOADS, DEBRIEF], ids=lambda p: p.name)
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

    for path in (LOADS, DEBRIEF):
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
    for path in (LOADS, DEBRIEF):
        used |= set(re.findall(r"\$env\.([A-Z_]+)", path.read_text(encoding="utf-8")))
    n8n_env = compose()["services"]["n8n"]["environment"]

    assert used == {"INGEST_URL", "INGEST_API_TOKEN", "ALERT_URL", "DEBRIEF_URL", "AGENT_URL"}
    assert used <= set(n8n_env)
    assert n8n_env["N8N_BLOCK_ENV_ACCESS_IN_NODE"] == "false"


def test_alerts_are_skipped_without_a_topic_and_outages_are_throttled() -> None:
    flow = nodes(workflow(LOADS))

    for name in ("Sessions given up", "Service down"):
        assert "if (!$env.ALERT_URL) return [];" in flow[name]["parameters"]["jsCode"]
    assert "6 * 3600 * 1000" in flow["Service down"]["parameters"]["jsCode"]
    assert "tick.debriefs" in flow["Races to debrief"]["parameters"]["jsCode"]


def test_the_debrief_workflow_answers_on_the_default_url() -> None:
    hook = nodes(workflow(DEBRIEF))["Debrief requested"]["parameters"]
    default = compose()["services"]["n8n"]["environment"]["DEBRIEF_URL"]

    assert default.endswith(f"/webhook/{hook['path']}}}") or default.endswith(f"/webhook/{hook['path']}")
    assert hook["httpMethod"] == "POST"
    assert hook["responseMode"] == "onReceived", "the scheduler must not wait for the writing"


def test_the_debrief_is_claimed_written_and_saved() -> None:
    flow = workflow(DEBRIEF)
    by_name = nodes(flow)
    route = flow["connections"]

    def targets(source: str, output: int = 0) -> set[str]:
        return {t["node"] for t in route[source]["main"][output]}

    assert targets("Debrief requested") == {"Race"}
    assert targets("Race") == {"Claim debrief"}
    assert targets("Claim debrief") == {"Only new"}
    assert targets("Claim debrief", 1) == {"Service down"}
    assert targets("Only new") == {"Write debrief"}
    assert targets("Write debrief") == {"Draft"}
    assert targets("Write debrief", 1) == {"Debrief failed"}
    assert targets("Save draft") == {"Debrief ready"}
    assert targets("Save draft", 1) == {"Debrief failed"}
    assert targets("Debrief failed") == {"Record failure", "Failure alert"}

    claim = by_name["Claim debrief"]["parameters"]
    assert (claim["method"], claim["url"]) == ("POST", "={{ $env.INGEST_URL }}/debriefs")
    assert "item.json.go === true" in by_name["Only new"]["parameters"]["jsCode"]
    write = by_name["Write debrief"]
    assert write["parameters"]["url"] == "={{ $env.AGENT_URL }}/v1/run"
    assert "skill: 'race.debrief'" in write["parameters"]["jsonBody"]
    assert write["parameters"]["options"]["timeout"] >= 600_000
    assert write["onError"] == "continueErrorOutput"
    save = by_name["Save draft"]["parameters"]
    assert (save["method"], save["url"]) == ("PUT", "={{ $env.INGEST_URL }}/debriefs/{{ $json.session_key }}")
    assert by_name["Record failure"]["parameters"]["url"].endswith("/failed")
    for name in ("Claim debrief", "Save draft", "Record failure"):
        header = by_name[name]["parameters"]["headerParameters"]["parameters"][0]
        assert header == {"name": "Authorization", "value": "=Bearer {{ $env.INGEST_API_TOKEN }}"}
    for name in ("Debrief ready", "Failure alert", "Service down"):
        assert "if (!$env.ALERT_URL) return [];" in by_name[name]["parameters"]["jsCode"]


def test_the_agent_runs_next_to_the_mcp_server() -> None:
    services = compose()["services"]
    agent = services["agent"]

    assert agent["environment"]["PITWALL_MCP_URL"] == "http://mcp:8000/mcp"
    assert agent["environment"]["HOST"] == "0.0.0.0"  # noqa: S104 - inside the container
    assert agent["ports"][0].startswith("127.0.0.1:")
    assert agent["env_file"] == [{"path": "../pitwall-agent/.env", "required": False}]
    assert agent["depends_on"]["mcp"]["condition"] == "service_healthy"
    mcp = services["mcp"]
    assert mcp["build"] == "../pitwall-mcp"
    assert mcp["env_file"] == [{"path": "../pitwall-mcp/.env", "required": False}]
    assert mcp["environment"]["HOST"] == "0.0.0.0"  # noqa: S104 - inside the container
    assert "DATABASE_URL" not in mcp["environment"], "the read-only login comes from its own .env"
    assert "ports" not in services["mcp"], "only the agent talks to the MCP server"
    assert services["n8n"]["environment"]["AGENT_URL"] == "${PITWALL_AGENT_URL:-http://agent:8000}"


def test_no_secret_is_written_in_a_workflow() -> None:
    for path in (LOADS, DEBRIEF):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"Bearer [A-Za-z0-9]", text)
        assert "ntfy.sh" not in text
        assert workflow(path)["active"] is False  # activation is done by n8n-setup
    assert not (WORKFLOWS / "pitwall-debrief-stub.json").exists(), "the stub was replaced in PW-19"


def test_the_stack_pins_images_and_keeps_ports_local() -> None:
    services = compose()["services"]

    assert re.fullmatch(r"n8nio/n8n:\d+\.\d+\.\d+", services["n8n"]["image"])
    assert services["n8n"]["image"] == services["n8n-setup"]["image"]
    assert services["n8n"]["ports"] == ["127.0.0.1:5678:5678"]
    assert services["ingest"]["ports"][0].startswith("127.0.0.1:")
    assert services["n8n"]["depends_on"]["n8n-setup"]["condition"] == "service_completed_successfully"
    assert "alembic upgrade head" in services["ingest"]["command"][-1]
