import argparse
import json
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from graph import CHECKPOINT_DB, build_graph


def main() -> None:
    parser = argparse.ArgumentParser(description="Multi-MCP Incident Commander")
    sub = parser.add_subparsers(dest="action", required=True)

    start_p = sub.add_parser("start", help="Gather MCP evidence, plan, and pause for approval")
    start_p.add_argument("incident_id", help="Unique incident thread ID (e.g. inc-101)")
    start_p.add_argument(
        "--query",
        default="checkout timeout 504 rollback rate limit",
        help="Incident keywords to search across runbooks and docs",
    )

    resume_p = sub.add_parser("resume", help="Resume a paused incident thread")
    resume_p.add_argument("incident_id", help="Incident thread ID")
    resume_p.add_argument("decision", choices=["approve", "reject"])

    args = parser.parse_args()
    config = {"configurable": {"thread_id": args.incident_id}}

    CHECKPOINT_DB.parent.mkdir(parents=True, exist_ok=True)
    with SqliteSaver.from_conn_string(str(CHECKPOINT_DB)) as checkpointer:
        app = build_graph(checkpointer)

        if args.action == "start":
            print(f"Gathering evidence across 3 MCP servers for '{args.incident_id}' ...")
            result = app.invoke(
                {
                    "incident_id": args.incident_id,
                    "query": args.query,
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
                },
                config=config,
            )
            if "__interrupt__" in result:
                payload = result["__interrupt__"][0].value
                print("\n=== PAUSED FOR HUMAN APPROVAL (saved to SQLite) ===")
                print(json.dumps(payload, indent=2))
                print("\nResume anytime with:")
                print(f"  python cli.py resume {args.incident_id} approve")
                print(f"  python cli.py resume {args.incident_id} reject")
            else:
                print("Finished:", result["final_status"])

        elif args.action == "resume":
            result = app.invoke(Command(resume=args.decision), config=config)
            print(f"\n=== RESUMED {args.incident_id} ===")
            print(f"Decision:     {result['decision']}")
            print(f"Final status: {result['final_status']}")
            if result.get("write_results"):
                print("Write results:")
                print(json.dumps(result["write_results"], indent=2))


if __name__ == "__main__":
    main()