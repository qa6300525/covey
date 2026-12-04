import argparse
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from covey.app.availability import check_or_raise, sample
from covey_maso.bridge import MasoBackend


class MasoPreflightTest(unittest.TestCase):
    def test_dispatch_and_watcher_check_desktop_readiness(self):
        backend = MasoBackend()
        parser = argparse.ArgumentParser()
        backend.add_cli_args(parser)
        ctx = backend.build_config(parser.parse_args([]))
        gateway = SimpleNamespace(runtime=SimpleNamespace(), harnesses={
            "maso": SimpleNamespace(context=ctx, backend=backend)})
        with patch("covey_maso.bridge.get", create=True) as health, patch("covey.app.availability.snapshot"):
            health.return_value = {"status": "ok", "master_ready": True}
            self.assertEqual(check_or_raise("maso", ctx, backend=backend)["status"], "configured")
            health.return_value["master_ready"] = False
            sample(gateway, SimpleNamespace(state_dir=None))
            self.assertEqual(gateway.runtime.availability_health["preflight"]["maso"]["status"], "unavailable")
            with self.assertRaises(ValueError):
                check_or_raise("maso", ctx, backend=backend)
            health.assert_called_with(19009, "/api/health")
