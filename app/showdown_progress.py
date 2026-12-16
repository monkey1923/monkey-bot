"""Read-only progress projection from persisted verified observations."""
def nest_progress(store, key, settings):
    saved = store.load(key)
    points = saved.get("points")
    known = type(points) is int and points >= 0
    target = settings.target
    pending = saved.get("pending") is not None
    return {
        "nest": key.nest,
        "event": key.event,
        "points": points if known else None,
        "target": target,
        "remaining": max(0, target - points) if known else None,
        "percent": min(100, points * 100 / target) if known else None,
        "status": ("verifying" if pending else "unknown" if not known
                   else "complete" if points >= target else "in_progress"),
        "claimed_phases": sorted(set(saved.get("claimed_phases", ()))),
        "source": "persisted_observation",
    }

def summarize_progress(store, keys, settings, *, owner, event):
    unique = dict.fromkeys(key for key in keys if key.owner == owner and key.event == event)
    rows = [nest_progress(store, key, settings) for key in unique]
    return {"total": len(rows),
            "complete": sum(row["status"] == "complete" for row in rows),
            "unknown": sum(row["status"] == "unknown" for row in rows),
            "nests": rows}
