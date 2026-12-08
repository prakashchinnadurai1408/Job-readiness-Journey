"""Offline export contracts: orchestration belongs in n8n, decisions in Python."""
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / "n8n" / "workflows"
IDS = [f"WF-{number:02d}" for number in range(1, 15)]


@pytest.fixture(scope="module")
def exports():
    workflows = {}
    for path in sorted(WORKFLOWS.glob("*.json")):
        workflow = json.loads(path.read_text())
        match = re.search(r"WF-\d{2}(?!\d)", workflow.get("name", ""))
        assert match, f"Workflow has no canonical ID: {path.name}"
        assert match[0] not in workflows, f"Duplicate workflow: {match[0]}"
        workflows[match[0]] = workflow
    assert set(workflows) == set(IDS), "All fourteen workflow exports are required"
    return workflows


@pytest.mark.parametrize("workflow_id", IDS)
def test_export_is_inactive_with_valid_graph(exports, workflow_id):
    workflow = exports[workflow_id]
    assert workflow.get("active") is False
    nodes = workflow["nodes"]
    names = [node["name"] for node in nodes]
    assert nodes and len(names) == len(set(names))
    ids = [node["id"] for node in nodes]
    assert len(ids) == len(set(ids))
    assert isinstance(workflow.get("settings"), dict)
    connections = workflow["connections"]
    for source, outputs in connections.items():
        assert source in names
        for output_type, ports in outputs.items():
            assert output_type == "main"
            for port in ports:
                for edge in port:
                    assert edge["node"] in names
                    assert edge["type"] == "main"
                    assert isinstance(edge["index"], int) and edge["index"] >= 0
    # Every node must be reachable from a real trigger, not merely named in JSON.
    reached = {node["name"] for node in nodes if node["type"].endswith(
        (".webhook", ".scheduleTrigger", ".errorTrigger", ".manualTrigger"))}
    assert reached
    pending = list(reached)
    while pending:
        source = pending.pop()
        for ports in connections.get(source, {}).values():
            for port in ports:
                for edge in port:
                    if edge["node"] not in reached:
                        reached.add(edge["node"])
                        pending.append(edge["node"])
    assert reached == set(names), f"Unreachable nodes: {set(names) - reached}"


@pytest.mark.parametrize("workflow_id", IDS)
def test_backend_path_and_no_local_gate_logic(exports, workflow_id):
    workflow = exports[workflow_id]
    http = [node for node in workflow["nodes"]
            if node["type"] == "n8n-nodes-base.httpRequest"]
    assert http, "Each workflow must call its backend automation endpoint"
    paths = []
    for node in http:
        parameters = node["parameters"]
        paths.extend(re.findall(r"/automation/(WF-\d{2})", parameters.get("url", "")))
        assert parameters.get("method") == "POST"
    assert paths and set(paths) == {workflow_id}
    for node in workflow["nodes"]:
        assert node["type"] not in {"n8n-nodes-base.if", "n8n-nodes-base.switch"}, (
            "Gate branching must remain in the backend")
        code = node.get("parameters", {}).get("jsCode", "")
        assert not re.search(r"\b(?:jd_pass|int_pass|a_factor|b_factor|psych_weight|"
                             r"jd_weight|interview_weight)\b", code)
        assert not re.search(r"\b(?:score|average|avg|readiness)\b\s*(?:>=|<=|>|<)",
                             code, re.IGNORECASE)


@pytest.mark.parametrize("workflow_id", IDS)
def test_triggers_and_no_embedded_credentials(exports, workflow_id):
    workflow = exports[workflow_id]
    types = {node["type"] for node in workflow["nodes"]}
    if workflow_id == "WF-14":
        assert "n8n-nodes-base.errorTrigger" in types
    if workflow_id in {"WF-09", "WF-11", "WF-13"}:
        assert "n8n-nodes-base.scheduleTrigger" in types
    for node in workflow["nodes"]:
        # Credential references are fine; exported secret values are not.
        for reference in node.get("credentials", {}).values():
            assert set(reference) <= {"id", "name"}
        text = json.dumps(node.get("parameters", {}))
        assert not re.search(r"-----BEGIN .*PRIVATE KEY|sk-ant-[A-Za-z0-9_-]+", text)
        assert not re.search(r"https?://[^/\s]+:[^/@\s]+@", text)
        assert not re.search(r"(?:WEBHOOK_SECRET|ANTHROPIC_API_KEY)\s*=\s*['\"]", text)
