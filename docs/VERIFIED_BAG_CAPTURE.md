# Verified Bag Inventory Capture

`InventoryObservationService` connects the Android screen observer to the
read-only inventory OCR parser.

## Safety behavior

- Captures the selected, currently owned guest through the existing session.
- Requires a positive screen classification whose ID is `bag` or begins with
  `bag.`; home, alliance, unknown, and unrecognized screens are rejected.
- Parses only the OCR text from that same capture.
- Carries the capture timestamp and exact Bag subsection into the result so
  downstream planning can judge freshness.
- Does not tap items, open boxes, spend resources, or press Use.

A successful capture is still an observation, not proof that OCR read every
row correctly. Unknown and malformed rows remain warnings. A caller should
block any spend decision when warnings make the relevant inventory uncertain.
