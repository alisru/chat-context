import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from ctx import config, control_panel, server
from ctx.db import connect, init_db


class TestControlPanelLayoutAndExtPin(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.td.name) / "config.json"
        self.db_path = Path(self.td.name) / "cp_test.sqlite"
        init_db(self.db_path)
        self.con = connect(self.db_path)
        self._orig_overrides = server.app.dependency_overrides.copy()
        server.app.dependency_overrides[server.get_con] = lambda: self.con
        self._orig_cfg_path = config.CONFIG_PATH
        self._orig_cache_key = config._CONFIG_CACHE_KEY
        self._orig_cache_val = config._CONFIG_CACHE_VAL
        config.CONFIG_PATH = self.cfg_path
        config._CONFIG_CACHE_KEY = None
        config._CONFIG_CACHE_VAL = None
        server._reset_allowed_extension_ids_cache()
        server._clear_unpinned_extension_id()
        server.app.state._warned_unpinned_ext_origin = False
        self.client = TestClient(server.app)

    def tearDown(self):
        config.CONFIG_PATH = self._orig_cfg_path
        config._CONFIG_CACHE_KEY = self._orig_cache_key
        config._CONFIG_CACHE_VAL = self._orig_cache_val
        server.app.dependency_overrides = self._orig_overrides
        self.con.close()
        server._reset_allowed_extension_ids_cache()
        server._clear_unpinned_extension_id()
        server.app.state._warned_unpinned_ext_origin = False
        self.td.cleanup()

    def test_default_config_has_allowed_extension_ids(self):
        self.assertIn("allowed_extension_ids", config.DEFAULT_CONFIG)
        self.assertEqual(config.DEFAULT_CONFIG["allowed_extension_ids"], [])

    def test_compute_flow_rows_wrapping(self):
        self.assertEqual(control_panel.compute_flow_rows([], 800), [])
        self.assertEqual(control_panel.compute_flow_rows([100, 120, 140], 500, gap_x=8), [[0, 1, 2]])
        # Simulate row3 controls (~560px total) plus right button group (~320px) at 852px inner width
        rows = control_panel.compute_flow_rows([100, 130, 120, 130, 125, 320], 852, gap_x=8)
        self.assertEqual(rows, [[0, 1, 2, 3, 4], [5]])
        # At 820px window (~776px inner width), ensure all indices preserved and never dropped
        rows_narrow = control_panel.compute_flow_rows([100, 130, 120, 130, 125, 320], 776, gap_x=8)
        flat = [i for r in rows_narrow for i in r]
        self.assertEqual(flat, [0, 1, 2, 3, 4, 5])
        # Oversized single item does not drop or hang
        self.assertEqual(control_panel.compute_flow_rows([900, 100], 400, gap_x=8), [[0], [1]])

    def test_unpinned_extension_warning_and_pin_flow(self):
        ext_a = "a" * 32
        ext_b = "b" * 32

        with patch.object(server.logger, "warning") as mock_warn:
            r = self.client.post(
                "/api/__ext_probe__",
                headers={"Origin": f"chrome-extension://{ext_a}"},
                json={},
            )
            self.assertEqual(r.status_code, 404)
            self.assertTrue(mock_warn.called)
            warn_args = " ".join(str(x) for x in mock_warn.call_args.args)
            self.assertIn(ext_a, warn_args)
            self.assertIn("data/config.json", warn_args)

        # Exposed to local/admin inspection
        r_ids = self.client.get("/api/security/extension-ids")
        self.assertEqual(r_ids.status_code, 200)
        self.assertEqual(r_ids.json()["unpinned_extension_ids"], [ext_a])
        self.assertEqual(r_ids.json()["allowed_extension_ids"], [])

        from types import SimpleNamespace
        local_req = SimpleNamespace(
            client=SimpleNamespace(host="127.0.0.1"),
            headers={"host": "127.0.0.1:8767"},
            url=SimpleNamespace(hostname="127.0.0.1"),
            base_url="http://127.0.0.1:8767/",
        )
        local_status = server.api_control_panel_status(local_req, con=self.con)
        self.assertIn(ext_a, local_status["unpinned_extension_ids"])

        # Remote TestClient request without loopback client does not leak unpinned_extension_ids
        r_st_tc = self.client.get("/api/control-panel/status")
        self.assertEqual(r_st_tc.status_code, 200)
        self.assertEqual(r_st_tc.json()["unpinned_extension_ids"], [])

        # Extension cannot self-pin
        r_self = self.client.post(
            "/api/security/pin-extension-id",
            headers={"Origin": f"chrome-extension://{ext_a}"},
            json={"extension_id": ext_a},
        )
        self.assertEqual(r_self.status_code, 403)

        # Invalid extension ID rejected
        r_bad = self.client.post("/api/security/pin-extension-id", json={"extension_id": "not-valid"})
        self.assertEqual(r_bad.status_code, 400)

        # Admin/local pin writes isolated config.json and clears unpinned list
        r_pin = self.client.post("/api/security/pin-extension-id", json={"extension_id": ext_a})
        self.assertEqual(r_pin.status_code, 200, r_pin.text)
        data = r_pin.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["allowed_extension_ids"], [ext_a])
        self.assertEqual(data["unpinned_extension_ids"], [])
        self.assertTrue(self.cfg_path.is_file())

        # Pinned ID is allowed, unapproved extension ID is blocked with 403
        r_ok = self.client.post(
            "/api/__ext_probe__",
            headers={"Origin": f"chrome-extension://{ext_a}"},
            json={},
        )
        self.assertEqual(r_ok.status_code, 404)

        r_block = self.client.post(
            "/api/__ext_probe__",
            headers={"Origin": f"chrome-extension://{ext_b}"},
            json={},
        )
        self.assertEqual(r_block.status_code, 403)

        # Remote request with admin bearer does not leak unpinned_extension_ids via status if non-local
        r_rem_st = self.client.get(
            "/api/control-panel/status",
            headers={
                "Authorization": f"Bearer {server.API_TOKEN}",
                "x-forwarded-for": "203.0.113.5",
            },
        )
        self.assertEqual(r_rem_st.status_code, 200)
        self.assertEqual(r_rem_st.json()["unpinned_extension_ids"], [])


if __name__ == "__main__":
    unittest.main()
