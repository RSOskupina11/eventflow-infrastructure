import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sync


class SyncTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name) / "dev"
        shutil.copytree(Path(__file__).resolve().parents[2] / "config/dev", self.directory)
        self.configs = sync.validate(self.directory)
        self.entries = {}
        self.transactions = []

    def post(self, path, body):
        if path == "kv/range":
            allowed = [sync.encode(f"/eventflow/dev/{service}/") for service in sync.SCHEMA]
            self.assertIn(body["key"], allowed)
            return {"kvs": self.entries.get(body["key"], [])}
        self.assertEqual(path, "kv/txn")
        self.transactions.append(body)
        return {"succeeded": True}

    def populate(self):
        for service, values in self.configs.items():
            prefix = f"/eventflow/dev/{service}/"
            self.entries[sync.encode(prefix)] = [
                {"key": sync.encode(prefix + name), "value": sync.encode(value), "mod_revision": "12"}
                for name, value in values.items()
            ]

    def test_validate_rejects_duplicate_missing_unknown_and_malformed(self):
        path = self.directory / "user-service.yaml"
        original = path.read_text()
        for content in [original + "\n" + original, "", 'unknown: "true"',
                        'app.registration.enabled: "other"', 'app.registration.enabled: "1"']:
            path.write_text(content)
            with self.assertRaises(ValueError):
                sync.validate(self.directory)

    def test_invitation_defaults_and_bounds(self):
        invitation = self.configs["invitation"]

        self.assertEqual(set(invitation), {
            "app.invitations.sending-enabled",
            "app.invitations.max-batch-size",
        })

        self.assertIn(
            invitation["app.invitations.sending-enabled"],
            ("true", "false"),
        )

        self.assertTrue(
            1 <= int(invitation["app.invitations.max-batch-size"]) <= 100
        )
        path = self.directory / "invitation-service.yaml"
        original = path.read_text()
        for size in ["0", "101"]:
            path.write_text(original.replace('"50"', f'"{size}"'))
            with self.assertRaises(ValueError):
                sync.validate(self.directory)

    def test_quota_bounds(self):
        path = self.directory / "guest-service.yaml"
        path.write_text(path.read_text().replace('"500"', '"50001"', 1))
        with self.assertRaises(ValueError):
            sync.validate(self.directory)

    def test_one_atomic_seed_then_no_writes(self):
        sync.reconcile("dev", self.configs, self.post)
        self.assertEqual(len(self.transactions), 1)
        writes = self.transactions.pop()["success"]
        expected = {sync.encode(f"/eventflow/dev/{service}/{key}")
                    for service, data in self.configs.items() for key in data}
        self.assertEqual({op["request_put"]["key"] for op in writes}, expected)
        self.populate()
        sync.reconcile("dev", self.configs, self.post)
        self.assertEqual(self.transactions, [])

    def test_only_explicit_retirement_deletes(self):
        self.populate()
        prefix = "/eventflow/dev/user/"
        key = sync.encode(prefix + "app.old")
        self.entries[sync.encode(prefix)].append({"key": key, "mod_revision": "15"})
        sync.reconcile("dev", self.configs, self.post)
        self.assertEqual(self.transactions, [])
        with patch.dict(sync.RETIRED, {"user": ("app.old",)}):
            sync.reconcile("dev", self.configs, self.post)
        self.assertEqual(self.transactions[0]["success"], [{"request_delete_range": {"key": key}}])

    def test_conflict_fails_closed(self):
        def conflict(path, body):
            return {"succeeded": False} if path == "kv/txn" else self.post(path, body)

        with self.assertRaises(RuntimeError):
            sync.reconcile("dev", self.configs, conflict)


if __name__ == "__main__":
    unittest.main()
