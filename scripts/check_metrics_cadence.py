"""Report delays between confirmed workflow runs without querying private data."""
from datetime import datetime, timezone
import json
import subprocess


def summarize(rows, now):
    # Ignore failures and unfinished runs, never convert missing data to zero.
    times = sorted(datetime.fromisoformat(row["startedAt"]) for row in rows
                   if row.get("conclusion") == "success" and row.get("headBranch") == "main")
    if not times:
        return {"samples": 0, "latest_utc": None, "age_minutes": None,
                "long_gaps": None, "max_gap_minutes": None}
    gaps = [(b - a).total_seconds() / 60 for a, b in zip(times, times[1:])]
    return {"samples": len(times), "latest_utc": times[-1].isoformat(),
            "age_minutes": round((now - times[-1]).total_seconds() / 60),
            "long_gaps": sum(value > 120 for value in gaps),
            "max_gap_minutes": round(max(gaps)) if gaps else None}


if __name__ == "__main__":
    output = subprocess.check_output([
        "gh", "run", "list", "--repo", "MatanCH2020/MyWhisper",
        "--workflow", "download-metrics.yml", "--branch", "main", "--limit", "30",
        "--json", "headBranch,startedAt,conclusion"], timeout=30)
    report = summarize(json.loads(output), datetime.now(timezone.utc))
    print(json.dumps(report))
    if report["samples"] < 2 or report["age_minutes"] > 120 or report["long_gaps"]:
        print("WARNING: insufficient coverage for hourly comparisons.")
