import unittest

from app.providers import (
    ProviderNotConfigured,
    ProviderRegistry,
    SimulatedAndroidProvider,
)


class ProviderAdapterTests(unittest.TestCase):
    def test_registry_requires_explicit_provider(self):
        registry = ProviderRegistry()
        with self.assertRaises(ProviderNotConfigured):
            registry.get("cloud")

    def test_registry_normalizes_names_and_rejects_duplicates(self):
        registry = ProviderRegistry()
        provider = SimulatedAndroidProvider()
        registry.register(provider)
        self.assertIs(registry.get(" SIMULATED "), provider)
        with self.assertRaises(ValueError):
            registry.register(provider)

    def test_simulated_lifecycle_is_persistent_only_in_memory_and_marked_fake(self):
        provider = SimulatedAndroidProvider()
        created = provider.provision(name="test-phone", region="test")
        self.assertEqual(created.state, "stopped")
        self.assertTrue(created.simulated)
        running = provider.start(created.external_id)
        self.assertEqual(running.state, "running")
        stopped = provider.stop(created.external_id)
        self.assertEqual(stopped.state, "stopped")
        self.assertTrue(stopped.simulated)
        self.assertFalse(provider.capabilities.persistent_instances)
        self.assertEqual(provider.capabilities.maximum_instances, 0)


if __name__ == "__main__":
    unittest.main()
