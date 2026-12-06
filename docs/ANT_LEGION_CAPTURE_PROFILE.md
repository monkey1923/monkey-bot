# Ant Legion capture profile

This profile is grounded in the nine gameplay screenshots supplied for
development. The eight nest screenshots are portrait captures at 710x1536
pixels. They show the same nest/home interface while the player scrolls across
different underground map areas. The final capture shows the Alliance overview.

## Screen families currently recognized

### `ant_legion_nest_home`

The captures consistently show the fixed bottom navigation labels:

- Quests
- Bag
- Alliance
- More

The left-side controls also show Build and Research, and the Queen label is
visible in one map position. The rule requires all four bottom-navigation
anchors plus at least one of Build, Research, or Queen. It is intended to
remain stable while the underground map is panned.

### `ant_legion_alliance_overview`

The Alliance capture shows the Alliance heading and overview options including
Alliance Territory, Alliance War, and Alliance Tech. The rule requires the
Alliance heading plus at least one of those overview options. Alliance Help is
also visible in the footer and is not treated as an exclusion.

## Important limits

- These are OCR text rules, not image-template or coordinate recognition.
- The home rule identifies the broad nest interface; it does not identify
  which map building is under a tap or whether a building has an available task.
- The Alliance rule identifies the overview, not individual sub-pages such as
  Alliance Tech, Alliance Event, Member Log, or Applications.
- Resource counters, timers, building levels, green upgrade arrows, red
  notification badges, and task availability are not yet parsed into structured
  state.
- The screenshots do not establish safe button coordinates for other device
  sizes, aspect ratios, UI scales, or languages.

The recognizer uses a 1.0 confidence threshold for these rules. If OCR misses
one of the required anchors, it returns unknown rather than guessing.

## Next calibration targets

Capture each target screen directly (not just the scrolling nest map): Quests,
Build, Research, troop training, resource collection, Bag, and the Showdown
event/quest detail screens. Capture both available and unavailable states.
For every action, use the verified-action runner and confirm the post-action
screen before advancing. Spending, purchases, and reward claims should remain
disabled until explicit safeguards and manual confirmation are implemented.
