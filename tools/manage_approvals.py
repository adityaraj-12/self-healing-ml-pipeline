import argparse
import json
import sys
from pathlib import Path

# Support direct execution: python tools/manage_approvals.py
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from healing.approval.approval_store import (
    ApprovalStore,
    current_source_revision,
)


DEFAULT_LEDGER = "artifacts/approvals/events.jsonl"


def build_parser():
    parser = argparse.ArgumentParser(
        description="Inspect and decide local human repair-approval requests."
    )
    parser.add_argument(
        "--ledger",
        default=DEFAULT_LEDGER,
        help="Approval event ledger path.",
    )

    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("list", help="List approval requests.")

    show = commands.add_parser("show", help="Show one complete approval request.")
    show.add_argument("approval_id")

    resume = commands.add_parser(
        "resume",
        help="Revalidate and execute an exactly approved repair.",
    )
    resume.add_argument("approval_id")

    for name in ("approve", "reject"):
        command = commands.add_parser(
            name,
            help=f"{name.capitalize()} one approval request.",
        )
        command.add_argument("approval_id")
        command.add_argument("--reviewer", required=True)
        command.add_argument("--reason", required=True)

    return parser


def main(
    argv=None,
    *,
    store=None,
    revision_provider=None,
    confirm=None,
    workflow=None,
):
    parser = build_parser()
    args = parser.parse_args(argv)

    if store is None:
        store = ApprovalStore(args.ledger)

    if revision_provider is None:
        revision_provider = current_source_revision

    if args.command == "list":
        requests = store.list_requests()

        if not requests:
            print("No approval requests found.")
            return 0

        summary = [
            {
                "approval_id": item["approval_id"],
                "candidate_id": item["candidate_id"],
                "incident_id": item["incident_id"],
                "status": item["status"],
                "expires_at": item["expires_at"],
            }
            for item in requests
        ]
        print(json.dumps(summary, indent=2))
        return 0

    try:
        request = store.get_request(args.approval_id)
    except (KeyError, ValueError, OSError) as exc:
        print(f"Cannot read approval request: {exc}", file=sys.stderr)
        return 2

    if args.command == "show":
        print(json.dumps(request, indent=2, ensure_ascii=False))
        return 0

    # Show the exact proposal and its validation evidence before any decision.
    review_details = {
        "approval_id": request["approval_id"],
        "status": request["status"],
        "candidate_id": request["candidate_id"],
        "incident_id": request["incident_id"],
        "candidate_payload_sha256": request["candidate_payload_sha256"],
        "source_revision": request["source_revision"],
        "expires_at": request["expires_at"],
        "candidate": request["candidate"],
        "incident": request["incident"],
        "validation_report": request["validation_report"],
    }

    print("\n========== REVIEW EXACT CANDIDATE ==========")
    print(json.dumps(review_details, indent=2, ensure_ascii=False))

    if args.command == "resume":
        if request["status"] != "approved":
            print(
                f"Resume refused: request status is {request['status']!r}.",
                file=sys.stderr,
            )
            return 2

        try:
            current_revision = revision_provider()
        except Exception as exc:
            print(
                f"Cannot verify current source revision: {exc}",
                file=sys.stderr,
            )
            return 2

        if current_revision != request["source_revision"]:
            print(
                "Resume refused: source revision differs from the approved "
                "request. Create a fresh candidate and approval request.",
                file=sys.stderr,
            )
            return 2

        expected = f"RESUME {args.approval_id}"

        if confirm is None:
            confirm = input

        print(
            "\nWARNING: resuming may execute the approved ML repair "
            "and write recovery artifacts."
        )

        try:
            supplied = confirm(
                f"Type exactly '{expected}' to continue: "
            ).strip()
        except (EOFError, KeyboardInterrupt):
            print("\nResume cancelled.")
            return 2

        if supplied != expected:
            print("Confirmation did not match. Recovery was not started.")
            return 2

        try:
            if workflow is None:
                from healing.approval.approval_workflow import ApprovalWorkflow

                workflow = ApprovalWorkflow(
                    store,
                    source_revision_provider=revision_provider,
                )

            result = workflow.resume(args.approval_id)

        except Exception as exc:
            print(
                f"Resume failed before a recovery result was returned: "
                f"{type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            return 1

        print("\n========== RESUMPTION RESULT ==========")
        print(json.dumps(result, indent=2, ensure_ascii=False, default=str))

        status = result.get("status")

        if status == "recovered":
            print("\nRecovery completed successfully.")
            return 0

        if status == "failed":
            print("\nRecovery was attempted but failed.", file=sys.stderr)
            return 1

        print(
            "\nRecovery did not complete. Inspect the result above.",
            file=sys.stderr,
        )
        return 2

    if args.command == "approve":
        try:
            current_revision = revision_provider()
        except Exception as exc:
            print(
                f"Cannot verify current source revision: {exc}",
                file=sys.stderr,
            )
            return 2

        if current_revision != request["source_revision"]:
            print(
                "\nApproval refused: runtime source has changed since "
                "the request was created.",
                file=sys.stderr,
            )
            print(
                "Create a new candidate and approval request from the "
                "current source revision.",
                file=sys.stderr,
            )
            return 2

        expected = f"APPROVE {args.approval_id}"
    else:
        # Rejecting cannot authorize execution. Bind the rejection to
        # the exact original request even if the source has since changed.
        current_revision = request["source_revision"]
        expected = f"REJECT {args.approval_id}"

    if confirm is None:
        confirm = input

    try:
        supplied = confirm(
            f"\nType exactly '{expected}' to confirm: "
        ).strip()
    except (EOFError, KeyboardInterrupt):
        print("\nDecision cancelled.")
        return 2

    if supplied != expected:
        print("Confirmation did not match. No decision was recorded.")
        return 2

    try:
        if args.command == "approve":
            result = store.approve_request(
                approval_id=args.approval_id,
                candidate=request["candidate"],
                source_revision=current_revision,
                reviewer=args.reviewer,
                reason=args.reason,
            )
        else:
            result = store.reject_request(
                approval_id=args.approval_id,
                candidate=request["candidate"],
                source_revision=current_revision,
                reviewer=args.reviewer,
                reason=args.reason,
            )

    except (KeyError, ValueError, OSError, RuntimeError) as exc:
        print(f"Decision was not recorded: {exc}", file=sys.stderr)
        return 2

    print("\nDecision recorded:")
    print(json.dumps(result, indent=2))
    print(
        "\nThis records a review decision only. "
        "It does not execute or authorize recovery."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
