# Showdown OCR card reader and read-only preflight

The Showdown reader currently accepts only blank-line-separated OCR blocks with
explicit `Quest:`, `Points:`, and `Type:` labels. Optional `Required:` and
`Available:` fields are treated as explicit OCR values. Any missing, duplicate,
or unrecognized line marks that card `needs_review`.

`plan_showdown_cards(instance_id, ocr_text, bag_observation)` is a read-only
adapter for multiple cards belonging to one nest. It retains the OCR card
ordinal and local quest ID, rejects cards needing review before policy
evaluation, and runs recognized cards through the existing fresh-Bag
preflight. A wrong-nest, stale, non-Bag, or warning-bearing inventory
observation blocks the card. A card's `Available:` value is used only as the
quest-specific observed amount; unrelated Bag counts are never substituted.

`plan_showdown_fleet({instance_id: (ocr_text, bag_observation), ...})` builds
independent per-nest plans in stable instance-ID order. Each nest uses only its
own OCR and Bag observation; one malformed entry is reported as an error
without discarding the other nest plans. Summary counts distinguish ready,
blocked, and review-needed cards. This remains an in-process planning helper,
not a live fleet API endpoint.

This is planning output only. It does not accept quests, mutate the task queue,
spend items, open boxes, send marches, collect rewards, or claim to identify
actual game-card boundaries. The OCR format is an intermediate contract, not
yet calibrated against real Ant Legion Showdown screenshots. Do not enable
automated quest acceptance until real captures validate the card segmentation,
text recognition, quest-type mapping, and amount extraction.

Collection/transportation eligibility remains separate from tile safety:
unknown/occupied tiles and any destination already reserved by another nest
must continue to block march dispatch.
