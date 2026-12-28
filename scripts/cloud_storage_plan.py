"""Read-only storage planning for a single persistent Android instance."""
import re
import shutil
from pathlib import Path

def plan(root, instance_id, budget_mib, reserve_mib=2048):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", instance_id):
        raise ValueError("Invalid instance identifier")
    if type(budget_mib) is not int or type(reserve_mib) is not int or budget_mib <= 0 or reserve_mib < 0:
        raise ValueError("Invalid storage budget")
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Storage root must be a directory")
    target = root / instance_id
    occupied = target.exists() or target.is_symlink()
    free = shutil.disk_usage(root).free // (1024 * 1024)
    return {"instance_id": instance_id, "target": str(target),
            "occupied": occupied, "free_mib": free,
            "required_mib": budget_mib + reserve_mib,
            "ready_for_provisioning": not occupied and free >= budget_mib + reserve_mib}
