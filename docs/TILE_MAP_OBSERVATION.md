# Tile Map Observation

`app/tile_map_observation.py` defines the conservative evidence boundary for
resource-tile dispatch. A tile is eligible only when a fresh (default five
seconds), timezone-aware observation explicitly identifies it as CLEAR.

The initial parser accepts structured rows of the form:

`TILE <tile-id> CLEAR`
`TILE <tile-id> OCCUPIED`
`TILE <tile-id> INCOMING`
`TILE <tile-id> UNKNOWN`

OCCUPIED and INCOMING always block. Missing, unrecognized, stale, or ambiguous
evidence also blocks. The parser does not claim that arbitrary Ant Legion OCR
already provides these rows: the actual map UI reader still needs calibration
and real captures showing tile identity, occupants, and incoming marches.
Until that integration is validated, do not enable automatic collection.
