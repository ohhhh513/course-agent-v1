"""Read-only readiness, without credentials, paths or model network requests."""
import importlib.metadata
import sys
from pathlib import Path


def dependency_report():
    from packaging.requirements import Requirement
    issues, versions = [], {}
    for line in (Path(__file__).parents[2] / "requirements.txt").read_text(encoding="utf-8-sig").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        requirement = Requirement(line)
        if requirement.marker and not requirement.marker.evaluate():
            continue
        try:
            version = importlib.metadata.version(requirement.name)
            versions[requirement.name] = version
            if requirement.specifier and version not in requirement.specifier:
                issues.append({"package": requirement.name, "reason": "version", "expected": str(requirement.specifier), "actual": version})
        except importlib.metadata.PackageNotFoundError:
            issues.append({"package": requirement.name, "reason": "missing"})
    if sys.version_info[:2] != (3, 11):
        issues.append({"package": "Python", "reason": "version", "expected": "3.11"})
    return {"ok": not issues, "issues": issues, "versions": versions}


def agent_runtime():
    from app.agent_st.agent.config import get_settings
    from app.agent_st.agent import llm, sdk_runner
    config = get_settings()
    requested = config.agent_runtime
    live = llm.chat_available()
    actual = "sdk" if requested == "sdk" and sdk_runner.available() else "legacy"
    return {"requested": requested, "actual": actual, "mode": "live" if live else "demo",
            "sdkAvailable": not bool(sdk_runner._SDK_ERROR),
            "fallback": requested == "sdk" and actual != "sdk"}


def readiness(engine):
    from sqlalchemy import text, inspect
    database, reason = False, ""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            database = all(inspect(conn).has_table(name) for name in ("users", "courses", "chat_messages"))
            if not database:
                reason = "required_tables_missing"
    except Exception as exc:
        reason = type(exc).__name__
    analysis = sys.modules.get("app.services.daily_learning_analysis")
    instance = getattr(analysis, "_scheduler", None)
    scheduler = bool(instance and instance.running)
    dependencies = dependency_report()
    ready = database and scheduler and dependencies["ok"]
    return {"status": "ready" if ready else "degraded", "ready": ready,
            "database": {"ready": database, "reason": reason}, "scheduler": {"running": scheduler},
            "dependencies": {"ok": dependencies["ok"], "issues": dependencies["issues"]},
            "agent": agent_runtime()}
