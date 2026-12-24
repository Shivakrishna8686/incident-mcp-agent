import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, TypedDict

from dotenv import load_dotenv
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from openai import OpenAI

import mcp_hub

load_dotenv()

MODEL = os.environ.get("MODEL", "gemini-3.5-flash-lite")
CHECKPOINT_DB = Path("./data/checkpoints.db").resolve()
INCIDENT_LOG = Path("./data/incident_log.jsonl").resolve()


class IncidentState(TypedDict):
    incident_id: str
    query: str
    evidence: dict[str, Any]
    ticket_id: int
    severity: Literal["low", "medium", "high"]
    triage_summary: str
    note_title: str
    note_body: str
    citations: list[str]
    decision: str
    write_results: dict[str, Any]
    final_status: str


PLAN_PROMPT = (
    "You are an incident commander. Given tool outputs from three MCP servers "
    "(triage-mcp tickets & runbooks, hybrid-rag-docs engineering docs, and remote-mcp-server notes), "
    "produce a concise action plan. Respond with valid JSON only:\n"
    "{\n"
    '  "ticket_id": 1,\n'
    '  "severity": "low"|"medium"|"high",\n'
    '  "triage_summary": "2-3 sentence draft triage note citing runbooks/docs",\n'
    '  "note_title": "Short follow-up title (max 60 chars)",\n'
    '  "note_body": "Actionable personal follow-up note (max 300 chars)",\n'
    '  "citations": ["source1", "source2"]\n'
    "}"
)


def _normalize_severity(value: Any) -> Literal["low", "medium", "high"]:
    v = str(value or "medium").strip().lower()
    if v in ("low", "medium", "high"):
        return v  # type: ignore[return-value]
    return "medium"


# --- Node 1: Gather read-only evidence across all 3 MCP servers ---
def gather_evidence(state: IncidentState) -> dict:
    evidence = mcp_hub.gather_incident_evidence(state["query"])
    return {"evidence": evidence}


# --- Node 2: Synthesize cited action plan with LLM ---
def plan_response(state: IncidentState) -> dict:
    client = OpenAI()
    user_content = (
        f"Incident ID: {state['incident_id']}\n"
        f"Query: {state['query']}\n\n"
        f"MCP Evidence:\n{json.dumps(state['evidence'], indent=2)[:14000]}"
    )
    resp = client.chat.completions.create(
        model=MODEL,
        temperature=0,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": PLAN_PROMPT},
            {"role": "user", "content": user_content},
        ],
    )
    raw = (resp.choices[0].message.content or "{}").strip()
    data = json.loads(raw)

    try:
        ticket_id = max(1, int(data.get("ticket_id", 1)))
    except (TypeError, ValueError):
        ticket_id = 1

    return {
        "ticket_id": ticket_id,
        "severity": _normalize_severity(data.get("severity")),
        "triage_summary": str(data.get("triage_summary", "Review incident evidence.")).strip(),
        "note_title": str(data.get("note_title", f"Follow-up: {state['incident_id']}")).strip()[:80],
        "note_body": str(data.get("note_body", "Verify mitigation steps with on-call.")).strip()[:500],
        "citations": [str(c) for c in data.get("citations", [])],
    }


# --- Node 3: Human approval pause (NO side effects!) ---
def human_approval(state: IncidentState) -> dict:
    decision = interrupt({
        "incident_id": state["incident_id"],
        "ticket_id": state["ticket_id"],
        "severity": state["severity"],
        "triage_summary": state["triage_summary"],
        "note_title": state["note_title"],
        "note_body": state["note_body"],
        "citations": state["citations"],
        "prompt": "Approve writing draft triage note + remote follow-up note? ('approve' or 'reject')",
    })
    return {"decision": str(decision).strip().lower()}


def route_after_approval(state: IncidentState) -> str:
    return "execute_actions" if state.get("decision") == "approve" else "discard_plan"


# --- Node 4a: Execute MCP writes ONLY after approval ---
def execute_actions(state: IncidentState) -> dict:
    write_results = mcp_hub.execute_approved_writes(
        ticket_id=state["ticket_id"],
        severity=state["severity"],
        triage_summary=state["triage_summary"],
        note_title=state["note_title"],
        note_body=state["note_body"],
    )
    INCIDENT_LOG.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "incident_id": state["incident_id"],
        "ticket_id": state["ticket_id"],
        "severity": state["severity"],
        "citations": state["citations"],
        "write_results": write_results,
    }
    with INCIDENT_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")
    return {"write_results": write_results, "final_status": "executed"}


# --- Node 4b: Clean rejection path ---
def discard_plan(state: IncidentState) -> dict:
    return {"write_results": {}, "final_status": "rejected"}


def build_graph(checkpointer):
    builder = StateGraph(IncidentState)
    builder.add_node("gather_evidence", gather_evidence)
    builder.add_node("plan_response", plan_response)
    builder.add_node("human_approval", human_approval)
    builder.add_node("execute_actions", execute_actions)
    builder.add_node("discard_plan", discard_plan)

    builder.add_edge(START, "gather_evidence")
    builder.add_edge("gather_evidence", "plan_response")
    builder.add_edge("plan_response", "human_approval")
    builder.add_conditional_edges(
        "human_approval",
        route_after_approval,
        {"execute_actions": "execute_actions", "discard_plan": "discard_plan"},
    )
    builder.add_edge("execute_actions", END)
    builder.add_edge("discard_plan", END)

    return builder.compile(checkpointer=checkpointer)