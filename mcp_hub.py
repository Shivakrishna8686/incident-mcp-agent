import asyncio
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
import httpx2 as httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

load_dotenv()

TRIAGE_DIR = Path(os.environ.get("TRIAGE_MCP_DIR", r"D:\AI Project\triage-mcp")).resolve()
RAG_DIR = Path(os.environ.get("HYBRID_RAG_DIR", r"D:\AI Project\hybrid-rag-docs")).resolve()
REMOTE_MCP_URL = os.environ.get(
    "REMOTE_MCP_URL", "https://remote-mcp-server-qmon.onrender.com/mcp"
).strip()
REMOTE_MCP_TOKEN = os.environ.get("REMOTE_MCP_TOKEN", "").strip()


def _venv_python(project_dir: Path) -> str:
    win_py = project_dir / ".venv" / "Scripts" / "python.exe"
    if win_py.exists():
        return str(win_py)
    unix_py = project_dir / ".venv" / "bin" / "python"
    if unix_py.exists():
        return str(unix_py)
    return "python"


def _extract_text(res) -> str:
    if not res or not getattr(res, "content", None):
        return ""
    return "\n".join(getattr(c, "text", str(c)) for c in res.content).strip()


async def _call_stdio(
    project_dir: Path, script_name: str, calls: list[tuple[str, dict[str, Any]]]
) -> dict[str, Any]:
    script_path = project_dir / script_name
    if not script_path.exists():
        return {"error": f"Server script not found: {script_path}"}

    params = StdioServerParameters(
        command=_venv_python(project_dir),
        args=[str(script_path)],
        cwd=str(project_dir),
        env=os.environ.copy(),
    )
    out: dict[str, Any] = {}
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            for tool_name, arguments in calls:
                res = await session.call_tool(tool_name, arguments)
                out[tool_name] = {
                    "is_error": bool(res.is_error),
                    "text": _extract_text(res),
                }
    return out


async def _call_remote(
    url: str, token: str, calls: list[tuple[str, dict[str, Any]]]
) -> dict[str, Any]:
    if not url or not token:
        return {"skipped": "REMOTE_MCP_URL or REMOTE_MCP_TOKEN not set."}

    headers = {"Authorization": f"Bearer {token}"}
    http_client = create_mcp_http_client(headers=headers, timeout=httpx.Timeout(60.0))
    out: dict[str, Any] = {}
    async with http_client:
        async with streamable_http_client(url, http_client=http_client) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                for tool_name, arguments in calls:
                    res = await session.call_tool(tool_name, arguments)
                    out[tool_name] = {
                        "is_error": bool(res.is_error),
                        "text": _extract_text(res),
                    }
    return out


async def _gather_all(incident_query: str) -> dict[str, Any]:
    triage_calls = [
        ("query_tickets", {"status": "open", "limit": 5}),
        ("search_runbooks", {"query": incident_query[:80]}),
    ]
    rag_calls = [
        ("search_docs", {"query": incident_query[:200]}),
    ]
    remote_calls = [
        ("whoami", {}),
        ("list_my_notes", {"limit": 5}),
    ]

    triage_res, rag_res, remote_res = await asyncio.gather(
        _call_stdio(TRIAGE_DIR, "server.py", triage_calls),
        _call_stdio(RAG_DIR, "mcp_server.py", rag_calls),
        _call_remote(REMOTE_MCP_URL, REMOTE_MCP_TOKEN, remote_calls),
        return_exceptions=True,
    )

    def _wrap(res):
        return {"error": str(res)} if isinstance(res, Exception) else res

    return {
        "triage_mcp": _wrap(triage_res),
        "hybrid_rag_docs": _wrap(rag_res),
        "remote_mcp_server": _wrap(remote_res),
    }


def gather_incident_evidence(incident_query: str) -> dict[str, Any]:
    """Query triage-mcp, hybrid-rag-docs, and remote-mcp-server concurrently."""
    return asyncio.run(_gather_all(incident_query))


async def _execute_writes(
    ticket_id: int,
    severity: str,
    triage_summary: str,
    note_title: str,
    note_body: str,
) -> dict[str, Any]:
    triage_write = _call_stdio(
        TRIAGE_DIR,
        "server.py",
        [
            (
                "create_draft_note",
                {
                    "ticket_id": max(1, int(ticket_id)),
                    "severity": severity,
                    "summary": triage_summary[:500],
                },
            )
        ],
    )
    remote_write = _call_remote(
        REMOTE_MCP_URL,
        REMOTE_MCP_TOKEN,
        [
            (
                "add_my_note",
                {
                    "title": note_title[:80],
                    "body": note_body[:500],
                    "priority": severity,
                },
            )
        ],
    )

    triage_res, remote_res = await asyncio.gather(
        triage_write, remote_write, return_exceptions=True
    )

    def _wrap(res):
        return {"error": str(res)} if isinstance(res, Exception) else res

    return {
        "triage_mcp": _wrap(triage_res),
        "remote_mcp_server": _wrap(remote_res),
    }


def execute_approved_writes(
    ticket_id: int,
    severity: str,
    triage_summary: str,
    note_title: str,
    note_body: str,
) -> dict[str, Any]:
    """Write approved triage draft + remote follow-up note across MCP servers."""
    return asyncio.run(
        _execute_writes(ticket_id, severity, triage_summary, note_title, note_body)
    )