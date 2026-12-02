"""Read-only checks using the interpreter selected by start.bat."""
import argparse
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int)
    args = parser.parse_args()
    try:
        from app.services.runtime_health import dependency_report, agent_runtime
        report = dependency_report()
    except Exception as exc:
        print("[FAIL] Environment diagnostics unavailable:", type(exc).__name__)
        print("Install backend/requirements.txt into this interpreter.")
        return 1
    for issue in report["issues"]:
        print("[FAIL]", issue["package"], issue["reason"], issue.get("actual", ""), issue.get("expected", ""))
    try:
        runtime = agent_runtime()
        print("[runtime] requested=", runtime["requested"], "actual=", runtime["actual"], "mode=", runtime["mode"])
        if runtime["fallback"]:
            print("[WARN] SDK unavailable; legacy fallback is active.")
    except Exception as exc:
        print("[FAIL] Runtime import:", type(exc).__name__)
        report["ok"] = False
    if args.port:
        with socket.socket() as sock:
            try:
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                sock.bind(("127.0.0.1", args.port))
            except OSError:
                print("[FAIL] Port", args.port, "is occupied or unavailable. No process was stopped.")
                return 1
    if not report["ok"]:
        print("Install the pinned backend/requirements.txt in the selected environment, then rerun --check.")
        return 1
    print("[OK] Python, pinned dependencies and port checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
