# Inventory handling foundation

This module turns the visible Bag labels from the supplied Ant Legion screenshots
into a conservative item catalog. It does **not** hard-code the screenshot's
owned counts: counts must be read from the current nest at runtime.

## Rules

- Resource packs are eligible only against a measured resource deficit.
- Building, research, and training speedups require a matching task to be active
  and explicitly enabled.
- Attack, defense, capacity buffs, and shields require an explicitly enabled
  combat/rally/shield task.
- Diamond Boxes and optional/choice boxes are never opened automatically.
- Unclassified items fail closed and require review.
- The catalog is a decision layer only; it does not tap the game UI.

## Screenshot-derived examples

- Resource & Speed: food packs, leaves packs, building/research/training speedups.
- War: army attack/defense/capacity buffs and 2-hour/8-hour shields.
- Treasure: Pinball, Diamond Box, Premium Advance Choice Box, Optional Army Gene
  Box, Advance Choice Box, Optional Upgrade Box, Optional Evolving Box.
- Misc: Pickaxe, Flag Capture Medal, Command EXP packs, Dragonfly Egg.
- Recently Obtained: Legacy Advancer, Gear Advancer, and level-specific Supply Boxes.

The screenshots do not establish rules for every item, all resource denominations,
or when the game displays confirmation dialogs. Add new item rules only after
observing the relevant item and its intended use in-game.
