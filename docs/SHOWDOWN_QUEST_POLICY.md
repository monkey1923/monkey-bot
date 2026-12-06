# Showdown Quest Eligibility Policy

`app.showdown_policy` is a read-only, fail-closed classifier for observed
quest cards. It does not accept quests, open boxes, spend items, dispatch
marches, or collect Showdown rewards. Reward collection remains manual.

## Confirmed policy inputs

- Mystery/unknown quests and quests below 120 points are blocked.
- 240-point box quests are excluded.
- Evolution, Legacy, and Amber box quests are excluded.
- Gear, Gene, Cell, and Totem box quests are eligible only at the confirmed
  thresholds: 20 matching boxes for 120 points, or 80 for 176 points.
  Missing or insufficient observed counts block eligibility. No box is opened.
- Confirmed examples: 25,000 diamonds for 132 points; four Predator rallies
  for 140 points; 360,000 Snail organs for 120 points. The matching observed
  amount must be supplied before the policy marks these eligible.
- Collection and transportation are recognized kinds, but still require
  explicit requirement and available-amount observations. A positive policy
  result is not permission to launch a march: resource-tile occupancy and
  incoming-march reservation checks remain independent hard gates.

## Decision states

- `eligible`: all facts covered by an explicit rule are present.
- `blocked`: the quest is disallowed or a required fact/count is missing.
- `needs_review`: the quest type or point threshold is not covered by the
  confirmed policy and needs human interpretation.

The policy does not infer quest type from fuzzy text, assume missing inventory
is zero, or generalize one example to other point values. The caller must pass
a verified, current quest observation and matching live inventory/availability
data. Screen recognition and calibration are separate prerequisites before
any game action can be enabled.


## Fresh-inventory integration

`app.showdown_preflight.plan_showdown_preflight` wraps the policy with a
per-nest Bag observation gate. It requires the observation to belong to the
same nest, come from a recognized Bag screen, contain no OCR/catalog warnings,
and be timezone-aware and no older than 30 seconds by default. The
quest-specific available amount must be supplied from a verified live
observation; it is never inferred from an unrelated Bag item or from missing
data.

This integration returns a decision only. It does not insert a task into the
multi-nest queue or trigger a game action. A positive Showdown decision is
still subject to verified quest-card recognition and any separate action
safety gates.


## Quest-card OCR recognition boundary

`app.showdown_quest_reader.parse_showdown_quest_cards` currently accepts only
blank-line-separated card blocks with explicit `Quest:`, `Points:`, and
`Type:` labels (and optional `Required:` / `Available:` values). Any
unrecognized line, missing field, or duplicate field marks that card
`needs_review`. It does not guess card boundaries, point values, quest kinds,
or amounts from ordinary free-form OCR.

This is a deliberately strict parser contract for tests and future calibrated
screen captures, not a claim that the current live Ant Legion Showdown screen
uses these labels. Actual game screenshots and representative OCR captures
are still needed before building a production screen recognizer or enabling
quest acceptance. No quest action is wired to this parser.
