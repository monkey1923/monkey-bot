# Offline Android screen observation

Monkey Bot now has a generic, offline screen-observation layer:

- `TesseractOCR` sends PNG bytes to a locally installed Tesseract binary over
  stdin. It does not write captures to disk or call a cloud OCR service.
- `ScreenRule` describes positive text anchors, optional alternative anchors,
  exclusion terms, and priority.
- `RuleScreenRecognizer` returns a screen ID only when the configured rule
  matches. Unknown or ambiguous screens remain unclassified.
- `AndroidScreenObserver` captures through the lease-guarded Android session,
  runs OCR, and returns dimensions, timestamp, recognized text, and match.

## Configuration is deliberately not guessed

No Ant Legion screen names, button coordinates, or quest labels are bundled.
Those must be built from real captures at the game's current resolution and
language. A rule can require several exact text anchors and exclude a known
overlay. Higher-priority, more-specific rules should be listed with a higher
priority value.

Example (illustrative only; these are not claimed to be verified Ant Legion
labels):

```python
rules = [
    ScreenRule(
        "example_home",
        all_terms=("example title",),
        any_terms=("example inbox", "example map"),
        none_terms=("example maintenance",),
        priority=10,
    )
]
observer = AndroidScreenObserver(
    worker.android_session(device_controller),
    TesseractOCR(),
    RuleScreenRecognizer(rules),
)
observation = observer.observe("profile-001")
```

Install Tesseract separately on the Linux host and ensure the binary is
available on PATH, or pass its explicit executable path. OCR is best-effort:
poor contrast, animation, localization, and small text can cause missed or
incorrect recognition. A missing match is safer than guessing a screen.
Screen recognition does not authorize taps or prove that a game action
succeeded. Future action workflows must verify the post-action screen/state
before advancing.

The host must have a working emulator, ADB serial mapping, and an active
worker-owned lease. iOS remains a management client, not an Android emulator
host.
