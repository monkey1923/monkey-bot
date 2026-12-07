"""Static syntax checks for executable host-runtime entry points."""
import unittest
from pathlib import Path


class HostRuntimeScriptSyntaxTests(unittest.TestCase):
    def test_host_agent_entrypoint_compiles(self):
        source = Path("scripts/run_host_agent.py").read_text(encoding="utf-8")
        compile(source, "scripts/run_host_agent.py", "exec")

    def test_android_runtime_checker_compiles(self):
        source = Path("scripts/check_android_runtime.py").read_text(encoding="utf-8")
        compile(source, "scripts/check_android_runtime.py", "exec")


if __name__ == "__main__":
    unittest.main()
