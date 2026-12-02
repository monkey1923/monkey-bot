import tempfile
import unittest
from pathlib import Path

from app.database import connect, initialize_database


class ProviderResourcePersistenceTests(unittest.TestCase):
    def test_provider_resource_is_linked_to_one_instance_and_not_account_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "monkey.sqlite3"
            initialize_database(path)
            with connect(path) as db:
                columns = {row["name"] for row in db.execute(
                    "PRAGMA table_info(provider_resources)"
                )}
                self.assertTrue({
                    "instance_id", "provider_name", "external_id",
                    "provider_state", "region", "endpoint", "simulated",
                    "created_at", "updated_at",
                }.issubset(columns))
                db.execute(
                    """INSERT INTO android_instances
                       (id,name,status,created_at,updated_at)
                       VALUES('instance-1','pool-001','planned','now','now')"""
                )
                db.execute(
                    """INSERT INTO provider_resources
                       (instance_id,provider_name,external_id,provider_state,
                        simulated,created_at,updated_at)
                       VALUES('instance-1','example-cloud','remote-123',
                              'stopped',0,'now','now')"""
                )
                row = db.execute(
                    "SELECT * FROM provider_resources WHERE instance_id='instance-1'"
                ).fetchone()
                self.assertEqual(row["external_id"], "remote-123")
                self.assertEqual(row["simulated"], 0)
                with self.assertRaises(Exception):
                    db.execute(
                        """INSERT INTO provider_resources
                           (instance_id,provider_name,external_id,provider_state,
                            simulated,created_at,updated_at)
                           VALUES('instance-1','example-cloud','remote-456',
                                  'stopped',0,'now','now')"""
                    )

    def test_provider_resource_is_removed_with_instance(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "monkey.sqlite3"
            initialize_database(path)
            with connect(path) as db:
                db.execute(
                    """INSERT INTO android_instances
                       (id,name,status,created_at,updated_at)
                       VALUES('instance-1','pool-001','planned','now','now')"""
                )
                db.execute(
                    """INSERT INTO provider_resources
                       (instance_id,provider_name,external_id,provider_state,
                        simulated,created_at,updated_at)
                       VALUES('instance-1','example-cloud','remote-123',
                              'stopped',0,'now','now')"""
                )
                db.execute("DELETE FROM android_instances WHERE id='instance-1'")
                count = db.execute("SELECT COUNT(*) FROM provider_resources").fetchone()[0]
                self.assertEqual(count, 0)


if __name__ == "__main__":
    unittest.main()
