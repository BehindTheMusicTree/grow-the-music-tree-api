"""Decide whether a measured operation passed. A response alone proves nothing: a worker can die around it."""

REQUIRED_METRICS = ("peak", "sampled_max", "events_before", "events_after", "pids_before", "pids_after")


def failures(measure: dict) -> list[str]:
    missing = [name for name in REQUIRED_METRICS if not measure.get(name)]
    if missing:
        return [f"missing metrics: {', '.join(missing)}"]
    found = []
    if not measure.get("running"):
        found.append("the container stopped")
    for event in ("oom", "oom_kill"):
        if (delta := measure["events_after"][event] - measure["events_before"][event]) > 0:
            found.append(f"{event} +{delta}")
    if set(measure["pids_before"]) != set(measure["pids_after"]):
        found.append(f"processes replaced: {measure['pids_before']} -> {measure['pids_after']}")
    for request in measure.get("requests") or [{"error": "no request"}]:
        if error := request.get("error"):
            found.append(error)
    return found
