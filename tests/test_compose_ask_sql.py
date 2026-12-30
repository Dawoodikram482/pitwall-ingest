"""The ask_sql part of the compose stack (PW-26): wiring, pinning and what stays private."""

import re

from tests.test_n8n_workflows import compose


def test_the_mcp_server_reaches_the_sql_service_with_the_shared_token() -> None:
    services = compose()["services"]
    mcp, sql = services["mcp"], services["sql"]

    assert mcp["environment"]["PITWALL_SQL_URL"] == "http://sql:8000"
    shared = "${ASK_API_TOKEN:-}"  # one setting, read by both
    assert mcp["environment"]["PITWALL_SQL_TOKEN"] == shared
    assert sql["environment"]["ASK_API_TOKEN"] == shared
    assert mcp["depends_on"]["sql"]["condition"] == "service_started"


def test_the_sql_service_reads_its_own_env_and_talks_to_the_model() -> None:
    sql = compose()["services"]["sql"]

    assert sql["build"] == "../pitwall-sql"
    assert sql["env_file"] == [{"path": "../pitwall-sql/.env", "required": False}]
    assert "DATABASE_URL" not in sql["environment"], "the read-only login comes from its own .env"
    assert sql["environment"]["LLAMA_URL"] == "http://llm:8080/v1"
    assert sql["ports"][0].startswith("127.0.0.1:")
    assert sql["depends_on"]["llm"]["condition"] == "service_started", "Groq answers while the model loads"


def test_the_model_server_is_cached_local_and_can_be_pinned() -> None:
    llm = compose()["services"]["llm"]
    command = llm["command"]

    # llama.cpp's CPU server image by default; LLM_IMAGE pins a tested digest
    assert re.fullmatch(r"\$\{LLM_IMAGE:-ghcr\.io/ggml-org/llama\.cpp:server\}", llm["image"])
    assert command[command.index("-hf") + 1].endswith(":Q4_K_M")
    assert command[command.index("-np") + 1] == "1", "one slot keeps the schema in the prompt cache"
    assert "--jinja" in command
    assert llm["environment"]["LLAMA_CACHE"] == "/models"
    assert "llm-models:/models" in llm["volumes"]
    assert llm["ports"][0].startswith("127.0.0.1:")
    assert "env_file" not in llm, "the model server gets the HF token and nothing else"
    assert "llm-models" in compose()["volumes"]


def test_the_ui_is_wired_to_the_services_and_local() -> None:
    ui = compose()["services"]["ui"]

    assert ui["build"] == "../pitwall-ui"
    assert ui["environment"]["AGENT_URL"] == "http://agent:8000"
    assert ui["environment"]["MCP_URL"] == "http://mcp:8000/mcp"
    assert ui["environment"]["INGEST_URL"] == "http://ingest:8000"
    token = "${INGEST_API_TOKEN:-}"  # noqa: S105 - the compose variable, not a secret
    assert ui["environment"]["INGEST_API_TOKEN"] == token
    assert ui["ports"][0].startswith("127.0.0.1:"), "the review tab holds the token: never public"
    assert "env_file" not in ui
