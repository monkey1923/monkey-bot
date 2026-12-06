# Stable Emulator Ports

Each bot-managed Android guest needs a stable ADB serial so Monkey Bot can
probe boot state, capture its screen, and send input to the correct guest.
The host agent now assigns an exclusive even-numbered emulator console port
from a persistent SQLite registry. Android's ADB serial is derived as
`emulator-<console-port>`, and the same port is passed to the emulator process
at launch.

The default range is 5554–65534 (even ports). A smaller range can be configured
with `emulator_first_console_port` and `emulator_last_console_port`. A specific
instance can pin a port with `emulator_console_port_for_instance`.

Assignments persist across agent restarts. Do not delete the registry while
guests are running or before their processes are confirmed stopped. This
registry prevents conflicts among Monkey Bot assignments; a host preflight and
real-device integration test must still check for conflicts with unrelated
emulator processes already using the same host ports.

This change solves stable guest addressing; it does not provision the Android
SDK, create AVDs automatically unless explicitly configured, install Ant
Legion, or prove multi-guest performance.
