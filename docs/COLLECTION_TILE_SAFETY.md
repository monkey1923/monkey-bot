# Collection Tile Reservation Guard

A resource collection march must never be sent to a tile another nest already
occupies or has a march travelling toward. This guard adds a persistent,
SQLite-backed reservation keyed by game state and tile ID.

Before a march is dispatched, the caller must obtain a fresh authoritative
tile check that includes both current occupants and incoming marches. Only an
explicit `occupancy="clear"` permits a reservation; occupied or unknown blocks.
The reservation is acquired atomically before the caller sends the march.

A reservation remains in `marching` until verified arrival, then remains
`occupied` until verified departure or cancellation. No automatic expiry is
used: silently expiring a march reservation could allow a second nest to
target the same tile while the first march is still travelling.

Important limitation: this is the safety gate, not yet the live map reader.
The game UI/map scanner and authoritative in-flight march detection still need
to be connected and validated against real gameplay. Until that is done,
collection dispatch must remain disabled rather than assume a tile is clear.


Duplicate tile rows in one OCR capture are treated as `unknown`, including repeated identical rows. A second OCR line must never overwrite an earlier occupied/incoming result with `CLEAR`; ambiguous evidence blocks the march.
