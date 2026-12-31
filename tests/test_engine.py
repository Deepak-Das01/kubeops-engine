"""Run with PYTHONPATH=installer python -m unittest discover -s tests."""
import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kubeops_installer import __version__, generator, service_ctl
from kubeops_installer.models import ClusterSpec

ROOT = Path(__file__).resolve().parents[1]


class EngineTests(unittest.TestCase):
    def test_versions(self):
        self.assertEqual((ROOT / "VERSION").read_text().strip(), __version__)
        for file in ("pyproject.toml", "static/index.html", "static/docs-content.html"):
            self.assertIn(__version__, (ROOT / "installer" / file).read_text())

    def test_protected_status(self):
        with patch.object(service_ctl, "_load_env_file", side_effect=PermissionError):
            self.assertEqual(service_ctl.cmd_status(None), 1)

    def test_primary_preserves_state(self):
        script = generator.BOOTSTRAP_SCRIPT.read_text()
        primary = script.split("bootstrap_primary() {", 1)[1].split("\n}", 1)[0]
        self.assertIn("Resuming primary bootstrap", primary)
        self.assertNotIn("kubeadm reset", primary)
        self.assertNotIn("rm -rf", primary)

    @patch("kubeops_installer.progress.seed_progress")
    def test_generated_guests(self, seed):
        for roles in (["control-plane"], ["control-plane"] * 3 + ["worker"]):
            nodes = [dict(hostname=f"node{i}.example.test", role=role,
                          ip=f"192.0.2.{10+i}") for i, role in enumerate(roles)]
            spec = ClusterSpec(nodes=nodes, cni="flannel" if len(roles) == 1 else "calico",
                               ssh_keys=[(ROOT / "ssh/id_ed25519.pub").read_text().strip()],
                               control_plane_endpoint="192.0.2.5:6443",
                               join_info_url="http://192.0.2.1:8787/api/cluster/join-info",
                               artifact_base_url="http://192.0.2.1:8787/artifacts")
            with tempfile.TemporaryDirectory() as tmp:
                out = generator.generate(spec, Path(tmp), butane_bin=generator.find_butane())
                self.assertEqual(len(list(out.glob("*.ign"))), len(nodes))
                for ign in out.glob("*.ign"):
                    files = {f["path"]: f for f in json.loads(ign.read_text())["storage"]["files"]}
                    for src in (generator.PREPARE_SCRIPT, generator.BOOTSTRAP_SCRIPT):
                        uri = files["/usr/local/bin/" + src.name]["contents"]["source"]
                        self.assertEqual(base64.b64decode(uri.split(",", 1)[1]), src.read_bytes())
                        self.assertEqual(src.read_bytes(), (ROOT / "bin" / src.name).read_bytes())
