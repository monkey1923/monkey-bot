"""Plan rotation from verified alliance membership and persisted progress."""
from .showdown_progress import summarize_progress

def alliance_progress(store, memberships, settings, *, owner, event, state, alliance):
    keys = [key for key, membership in memberships.items()
            if membership == (state, alliance)]
    return summarize_progress(store, keys, settings, owner=owner, event=event)

def rotation_candidates(report, last_served):
    """Oldest served first; unknown and pending nests need verification."""
    rows = [row for row in report["nests"] if row["status"] != "complete"]
    return sorted(rows, key=lambda row: (
        last_served.get(row["nest"], 0),
        0 if row["status"] == "verifying" else 1,
        row["nest"],
    ))
