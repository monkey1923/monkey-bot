# Read-only Bag inventory reader

`app/inventory_reader.py` parses OCR text from the Bag screen into a
per-capture inventory snapshot. A row such as `Food x1,000 4,002` is treated
as the item denomination and the currently visible owned count.

The reader:
- does not tap Use or change the game;
- attaches a known catalog rule when the label matches exactly;
- preserves unknown item rows but flags them for review;
- flags duplicate labels and malformed rows rather than silently merging them;
- does not treat a missing row as a zero count.

Counts are observations from one screen capture, not a durable inventory
ledger. OCR errors can still misread digits or labels. Before any future
spending action, the bot must re-open the relevant Bag category, re-read the
count, check the task's measured deficit, and verify the post-action count.
No action should be based on a stale snapshot or an unknown item.
