import json
import pytest
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

import graph
import mcp_hub


def fake_gather(query: str) -> dict:
    return {
        "triage_mcp": {"query_tickets": {"is_error": False, "text": "Ticket #1: 504 timeout"}},
        "hybrid_rag_docs": {"search_docs": {"is_error": False, "text": "Rollback via deploy.md"}},
        "remote_mcp_server": {"whoami": {"is_error": False, "text": '{"user":"alice"}'}},
    }


def fake_plan(state: dict) -> dict:
    return {
        "ticket_id": 1,
        "severity": "high",
        "triage_summary": "Checkout 504s match timeout-fix.md; follow rollback steps in deployments.md.",
        "note_title": "Checkout 504 follow-up",
        "note_body": "Confirm rollback completed and monitor 504 error rate for 15 minutes.",
        "citations": ["timeout-fix.md", "deployments.md#rollback"],
    }


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    ckpt_db = tmp_path / "checkpoints.db"
    inc_log = tmp_path / "incident_log.jsonl"
    writes = []

    def fake_writes(**kwargs):
        writes.append(kwargs)
        return {
            "triage_mcp": {"create_draft_note": {"is_error": False, "text": "Draft #7 created"}},
            "remote_mcp_server": {"add_my_note": {"is_error": False, "text": "Note #3 saved"}},
        }

    monkeypatch.setattr(graph, "CHECKPOINT_DB", ckpt_db.resolve())
    monkeypatch.setattr(graph, "INCIDENT_LOG", inc_log.resolve())
    monkeypatch.setattr(mcp_hub, "gather_incident_evidence", fake_gather)
    monkeypatch.setattr(graph, "plan_response", fake_plan)
    monkeypatch.setattr(mcp_hub, "execute_approved_writes", fake_writes)
    return {"ckpt_db": ckpt_db, "inc_log": inc_log, "writes": writes}


def _initial_state(incident_id: str) -> dict:
    return {
        "incident_id": incident_id,
        "query": "checkout timeout 504",
        "evidence": {},
        "ticket_id": 1,
        "severity": "medium",
        "triage_summary": "",
        "note_title": "",
        "note_body": "",
        "citations": [],
        "decision": "",
        "write_results": {},
        "final_status": "",
    }


def test_severity_normalization():
    assert graph._normalize_severity("HIGH") == "high"
    assert graph._normalize_severity("critical") == "medium"


def test_pause_performs_zero_mcp_writes(isolated_env):
    ckpt = str(isolated_env["ckpt_db"])
    cfg = {"configurable": {"thread_id": "inc-1"}}

    with SqliteSaver.from_conn_string(ckpt) as saver:
        app = graph.build_graph(saver)
        res = app.invoke(_initial_state("inc-1"), config=cfg)

    assert "__interrupt__" in res
    assert res["__interrupt__"][0].value["severity"] == "high"
    assert isolated_env["writes"] == []
    assert not isolated_env["inc_log"].exists()


def test_approve_executes_writes_across_separate_connections(isolated_env):
    ckpt = str(isolated_env["ckpt_db"])
    cfg = {"configurable": {"thread_id": "inc-2"}}

    with SqliteSaver.from_conn_string(ckpt) as saver:
        app = graph.build_graph(saver)
        app.invoke(_initial_state("inc-2"), config=cfg)

    with SqliteSaver.from_conn_string(ckpt) as saver:
        app = graph.build_graph(saver)
        res = app.invoke(Command(resume="approve"), config=cfg)

    assert res["final_status"] == "executed"
    assert len(isolated_env["writes"]) == 1
    assert isolated_env["writes"][0]["ticket_id"] == 1
    lines = isolated_env["inc_log"].read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["incident_id"] == "inc-2"


def test_reject_never_executes_writes(isolated_env):
    ckpt = str(isolated_env["ckpt_db"])
    cfg = {"configurable": {"thread_id": "inc-3"}}

    with SqliteSaver.from_conn_string(ckpt) as saver:
        app = graph.build_graph(saver)
        app.invoke(_initial_state("inc-3"), config=cfg)

    with SqliteSaver.from_conn_string(ckpt) as saver:
        app = graph.build_graph(saver)
        res = app.invoke(Command(resume="reject"), config=cfg)

    assert res["final_status"] == "rejected"
    assert isolated_env["writes"] == []
    assert not isolated_env["inc_log"].exists()


def test_resuming_finished_thread_does_not_duplicate_writes(isolated_env):
    ckpt = str(isolated_env["ckpt_db"])
    cfg = {"configurable": {"thread_id": "inc-4"}}

    with SqliteSaver.from_conn_string(ckpt) as saver:
        app = graph.build_graph(saver)
        app.invoke(_initial_state("inc-4"), config=cfg)
        app.invoke(Command(resume="approve"), config=cfg)
        app.invoke(Command(resume="approve"), config=cfg)

    assert len(isolated_env["writes"]) == 1