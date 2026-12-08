# Launching an Android guest

The host agent is the normal long-running manager for production guests. For a
single-host smoke test, the launch helper can provision one bot-managed AVD
from an already-installed system image, start it, and wait for Android to
report boot completion.

```bash
python scripts/launch_android_guest.py \
  --sdk-root "$ANDROID_SDK_ROOT" \
  --avd-home "$ANDROID_AVD_HOME" \
  --instance-id smoke-nest-001 \
  --avd-name monkeybot_0001 \
  --system-image 'system-images;android-35;google_apis;x86_64' \
  --console-port 5554 \
  --boot-timeout 240
```

The system image must already be installed. The helper does not download SDK
packages. AVD names must use the `monkeybot_` prefix, and console ports must
be unique even ports. A successful result reports the ADB serial (for example,
`emulator-5554`) and leaves the guest running for the host agent to manage.
A boot timeout triggers a stop attempt and returns a non-zero exit code.

This is a smoke-test helper, not a replacement for the host agent's lease,
capacity, recovery, and shutdown management. A successful unit test does not
prove that the target machine has a working KVM-backed Android environment;
run this command on the actual host to verify that.
