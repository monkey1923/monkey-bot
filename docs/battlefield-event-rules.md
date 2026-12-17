# Battlefield event rules — owner requirements
Draft recovered from prior discussions; verify against live event screens before implementation. Documentation only.

## Pollen and Wasteland
- Pollen has two alliances; Wasteland has three.
- Operator enters peace agreement separately for each opposing alliance. Never infer permission from missing agreement. Proposed fail-closed behavior.
- One designated participating nest per account.
- Strongest nests prioritize big flower, next strongest spikey, next pool; remaining nests occupy cirrus/flowers and reinforce.
- Operator handles FFA manually; stop automated event actions at FFA. Exact transition detection and agreement boundaries require confirmation.
- Initial occupation takes three minutes.

| Objective | Initial alliance points | Alliance points/min | Initial personal points | Personal points/min |
|---|---:|---:|---:|---:|
| Flower | 1200 | 240 | 1200 | 240 |
| Cirrus | 1200 | 240 | 1200 | 240 |
| Spikey | 3000 | 600 | 1500 | 300 |
| Pool | 3000 | 600 | 1500 | 300 |
| Big flower | 6000 | 1200 | 1800 | 360 |

Cirrus grants five additional relocation chances. Spikey grants 50% attack bonus; pool grants healing bonus (exact magnitude/effect to verify).
Bee passing an occupied flower, cirrus, spikey or pool: 9000 alliance and 3000 personal points. Big flower: 15000 alliance and 4000 personal points. Confirm Wasteland uses identical scoring before reuse.

## Garden Mayhem
- Red, blue and yellow teams.
- Take available objectives, prioritize NPC targets for points; avoid enemy players when NPC targets are available.
- Keep moving between available objectives, capture buildings and watering cans, prioritize center when appropriate.
- Use event water to revive troops.
- Reach 150000 personal points, then prioritize team points.
- One designated nest per account; verify event-specific eligibility.
- Exact scoring, objective priority ties, revival thresholds and timing require live confirmation.

## Integration boundary
Beard retains responsibility for runtime integration and live testing. No main branch changes, emulator changes or dashboard changes in this documentation commit. Do not activate unverified rules.
