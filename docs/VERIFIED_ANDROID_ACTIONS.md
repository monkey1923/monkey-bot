# Verified Android actions

`app/verified_actions.py` adds a conservative single-action execution layer.
Every `VerifiedAction` declares:

- the screen ID that must be visible before input;
- exactly one input kind (tap, swipe, key event, or text);
- the screen ID expected after the input.

The runner observes the guest before sending input. If the precondition does
not match or the screen is unknown, it sends nothing. After one input, it
observes again. It reports success only if the expected postcondition is
recognized.

A failed postcondition is **not** automatically retried. The input may have
reached the game even if the screen did not change, so blind retries could
double-collect, spend an item twice, or trigger duplicate operations. The
caller must inspect the guest and decide what to do next.

This runner deliberately executes one action at a time. It does not yet
schedule quests, infer button positions, or provide any preconfigured Ant
Legion actions. Action coordinates and screen IDs must be calibrated from
real screenshots on the target device resolution and game language. A
recognized screen is evidence from OCR rules, not proof of server-side game
state.

Before using a profile, configure its screen rules, test OCR against known
captures, and verify each action manually on a disposable/test nest. Avoid
purchase, spending, account transfer, alliance leadership, or other
irreversible actions until the game-specific workflow has explicit safeguards.
