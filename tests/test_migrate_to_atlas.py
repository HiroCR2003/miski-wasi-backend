import io
import unittest
from contextlib import nullcontext, redirect_stdout
from unittest.mock import MagicMock, call, patch

from deploy import migrate_to_atlas


class MigrateToAtlasTest(unittest.TestCase):
    def setUp(self):
        env = {
            "MONGO_SOURCE_URI": "mongodb://source.invalid",
            "MONGO_ATLAS_URI": "mongodb://target.invalid",
            "MONGO_SOURCE_DB": "miski_wasi",
            "MONGO_DB_NAME": "miski_wasi",
        }
        self.enterContext(patch.dict(migrate_to_atlas.os.environ, env))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.source_client, self.target_client = MagicMock(), MagicMock()
        self.constructor = self.enterContext(patch.object(
            migrate_to_atlas, "MongoClient", side_effect=[self.source_client, self.target_client]
        ))
        self.source_client.__enter__.return_value = self.source_client
        self.target_client.__enter__.return_value = self.target_client
        self.source_client.admin.command.return_value = {"topologyVersion": {"processId": "source"}}
        self.target_client.admin.command.return_value = {"topologyVersion": {"processId": "target"}}
        self.source = self.source_client["miski_wasi"]
        self.target = self.target_client["miski_wasi"]
        self.source.list_collections.return_value = [{"name": "orders", "type": "collection"}]
        self.source["orders"].count_documents.return_value = 1
        self.target.list_collections.return_value = []
        self.document = {"_id": 1, "orderNumber": "ORD-1"}

    def assert_client_lifecycle(self):
        self.constructor.assert_has_calls([
            call("mongodb://source.invalid", serverSelectionTimeoutMS=10000),
            call("mongodb://target.invalid", serverSelectionTimeoutMS=10000),
        ])
        for client in (self.source_client, self.target_client):
            client.__enter__.assert_called_once_with()
            client.admin.command.assert_called_once_with("hello")
            client.__exit__.assert_called_once_with(None, None, None)

    def test_main_dry_run_reports_counts_without_copying(self):
        self.assertEqual(migrate_to_atlas.main(["--dry-run"]), 0)
        self.assert_client_lifecycle()
        self.source["orders"].count_documents.assert_called_once_with({})
        self.source["orders"].find.assert_not_called()
        self.target.create_collection.assert_not_called()
        self.target.command.assert_not_called()
        self.assertIn("'orders': origen=1, destino=0", self.output.getvalue())

    def test_main_apply_copies_documents_indexes_and_verifies_counts(self):
        source_orders = self.source["orders"]
        source_orders.find.return_value.batch_size.return_value = nullcontext(iter([self.document]))
        source_orders.list_indexes.return_value = [
            {"name": "_id_", "key": {"_id": 1}},
            {"name": "order_number", "key": {"orderNumber": 1}, "unique": True},
        ]
        temporary = self.target.create_collection.return_value
        temporary.count_documents.return_value = 1
        self.target["orders"].count_documents.return_value = 1

        self.assertEqual(migrate_to_atlas.main(["--apply"]), 0)
        self.assert_client_lifecycle()
        self.target.create_collection.assert_called_once()
        self.assertTrue(self.target.create_collection.call_args.args[0].startswith("_miski_migration_"))
        temporary.insert_many.assert_called_once_with([self.document], ordered=True)
        temporary.create_indexes.assert_called_once()
        [index] = temporary.create_indexes.call_args.args[0]
        self.assertEqual(index.document["name"], "order_number")
        self.assertTrue(index.document["unique"])
        temporary.count_documents.assert_called_once_with({})
        temporary.rename.assert_called_once_with("orders", dropTarget=False)
        self.target["orders"].count_documents.assert_called_once_with({})
        self.assertIn("Colecciones verificadas: 1.", self.output.getvalue())
