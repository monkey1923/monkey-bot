"""Reward planner: runtime must re-read the phase and verify each claim."""
from dataclasses import dataclass
from .showdown_policy import Phase, choose_reward

THRESHOLDS = (500,1000,2000,3000,5000,6000,7000,8000,9000,10000,
              12000,14000,16000,18000,20000,23000,26000,29000,32000,
              35000,39000,43000,47000,51000,55000,60000,65000,70000,
              75000,80000,90000,100000,110000,120000,135000,150000)

@dataclass(frozen=True)
class RewardPhase:
    number: int
    achieved: bool
    claimed: bool
    candidates: tuple
    verified: bool

@dataclass(frozen=True)
class RewardDecision:
    action: str
    number: int = 0
    action_id: str = ""

def next_reward(*, phase, enabled, identity_verified, alliance_points,
                visible_phases, recorded_claims=()):
    if phase is not Phase.REWARDS or enabled is not True:
        return RewardDecision("stop")
    if identity_verified is not True or type(alliance_points) is not int or alliance_points < 0:
        return RewardDecision("review")
    rows = {}
    for row in visible_phases:
        if not 1 <= row.number <= 36 or row.number in rows:
            return RewardDecision("review")
        rows[row.number] = row
    for number, threshold in enumerate(THRESHOLDS, 1):
        if alliance_points < threshold:
            break
        if number in recorded_claims:
            continue
        row = rows.get(number)
        if row is None:
            return RewardDecision("scan_phase", number)
        if row.verified is not True:
            return RewardDecision("review", number)
        if row.claimed is True:
            return RewardDecision("record_claim", number)
        if row.achieved is not True:
            return RewardDecision("review", number)
        action_id = choose_reward(number, row.candidates, phase=phase,
                                  enabled=True, unlocked=True, claimed=False)
        if action_id is None:
            return RewardDecision("review", number)
        return RewardDecision("claim", number, action_id)
    return RewardDecision("done")
