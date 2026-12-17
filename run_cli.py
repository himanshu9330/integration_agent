"""Command-line interface entry point for AI Integration Builder."""

import json
import sys

from dotenv import load_dotenv

from pipeline.orchestrator import run_pipeline


def main() -> int:
    """Load environment variables, run the pipeline for a given URL, and print results."""
    load_dotenv()
    if len(sys.argv) < 2:
        print("Usage: python run_cli.py <docs_or_openapi_url>")
        return 1
    url = sys.argv[1]

    result = run_pipeline(url=url, progress=lambda stage: print(f"[stage] {stage}"))

    print("\n=== FINAL STATUS ===")
    print(result["status"])
    if result.get("error"):
        print(f"Error: {result['error']}")
    if result.get("path"):
        print(f"Generated file: {result['path']}")

    print("\n=== EXTRACTED SPEC ===")
    print(json.dumps(result.get("spec"), indent=2))

    print("\n=== ATTEMPT REPORTS ===")
    for idx, attempt in enumerate(result.get("attempts", []), start=1):
        print(f"\n--- Attempt {idx} ---")
        print("Validation:")
        for check in attempt.get("validation", []):
            print(f"  - {check['check']}: {check['status']} ({check['detail']})")
        print("Sandbox:")
        for scenario in attempt.get("sandbox", []):
            state = "PASS" if scenario["passed"] else "FAIL"
            print(f"  - {scenario['name']}: {state} ({scenario['detail']})")

    return 0 if result["status"] == "sandbox_passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
