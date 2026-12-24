# incident-mcp-agent

![CI](https://github.com/Shivakrishna8686/incident-mcp-agent/actions/workflows/ci.yml/badge.svg)

Multi-MCP **Incident Commander** built with **LangGraph** and **MCP 2.x**. Connects concurrently to **three separate MCP servers** (two local `stdio` servers and one live HTTPS Streamable HTTP server on Render), synthesizes a cited action plan, pauses to SQLite for human approval, and executes writes only after explicit `approve`.

## Connected MCP Servers

1. **`triage-mcp`** (local `stdio`): `query_tickets`, `search_runbooks`, `create_draft_note`
2. **`hybrid-rag-docs`** (local `stdio`): `search_docs` (BM25 + vector RRF search)
3. **`remote-mcp-server`** (live Render HTTPS Streamable HTTP): `whoami`, `list_my_notes`, `add_my_note`

## Workflow

1. **`gather_evidence`** - queries all 3 MCP servers concurrently (`asyncio.gather`) using read-only tools.
2. **`plan_response`** - synthesizes structured JSON (`ticket_id`, `severity`, `triage_summary`, `note_title`, `note_body`, `citations`) via `gemini-3.5-flash-lite`.
3. **`human_approval`** - side-effect-free LangGraph `interrupt()` node that saves state to `data/checkpoints.db` and exits cleanly.
4. **`execute_actions` / `discard_plan`** - on `approve`, calls `create_draft_note` on `triage-mcp` and `add_my_note` on live Render `remote-mcp-server` and logs to `data/incident_log.jsonl`. On `reject`, executes zero writes.

## Setup

```powershell
cd "D:\AI Project\incident-mcp-agent"
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Create a local `.env` (never commit it):

```env
OPENAI_API_KEY=<your-gemini-api-key>
OPENAI_BASE_URL=[https://generativelanguage.googleapis.com/v1beta/openai/](https://generativelanguage.googleapis.com/v1beta/openai/)
MODEL=gemini-3.5-flash-lite
TRIAGE_MCP_DIR=D:\AI Project\triage-mcp
HYBRID_RAG_DIR=D:\AI Project\hybrid-rag-docs
REMOTE_MCP_URL=[https://remote-mcp-server-qmon.onrender.com/mcp](https://remote-mcp-server-qmon.onrender.com/mcp)
REMOTE_MCP_TOKEN=<your-render-bearer-token>
```

## Usage

```powershell
# 1. Gather evidence across all 3 MCP servers and pause for approval
python cli.py start inc-101 --query "checkout timeout 504 rollback"

# 2. Resume in a separate process (approve writes; reject discards)
python cli.py resume inc-101 approve
```

## Tests

```powershell
pytest -v
```

`test_agent.py` runs **5 offline pytest tests** (no LLM, secrets, or running MCP servers required in CI):
- Severity normalization
- Pause performs zero MCP writes
- Cross-connection SQLite pause/approve executes writes once
- Reject never executes writes
- Re-resuming a completed thread never duplicates writes