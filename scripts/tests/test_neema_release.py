import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    "neema_release", Path(__file__).resolve().parents[1] / "neema-release.py"
)
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name)
        self.key = self.state / "private.pem"
        self.pub = self.state / "public.pem"
        subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519",
                        "-out", self.key], check=True)
        subprocess.run(["openssl", "pkey", "-in", self.key, "-pubout",
                        "-out", self.pub], check=True)
        self.api = "sha256:" + "1" * 64
        self.web = "sha256:" + "2" * 64
        self.baseline = dict(sequence=1, commit="a" * 40, api=self.api, web=self.web)
        (self.state / "active.json").write_text(json.dumps(self.baseline))
        self.candidate = self.state / "candidate.json"
        self.signature = self.state / "candidate.sig"

    def sign(self, sequence, commit):
        release.write_release(self.candidate, self.signature, self.key, sequence,
                              commit, self.api, self.web)

    def fetch(self, *args, **_kwargs):
        if args == ("show", "FETCH_HEAD:release.json"):
            return SimpleNamespace(stdout=self.candidate.read_bytes())
        if args == ("show", "FETCH_HEAD:release.sig"):
            return SimpleNamespace(stdout=self.signature.read_bytes())
        return SimpleNamespace(stdout=b"services: {}\n")

    def apply_with_fake_git(self, **kwargs):
        with patch.multiple(release, STATE=self.state, PUBLIC_KEY=self.pub), \
                patch.object(release, "git", side_effect=self.fetch) as git, \
                patch.object(release, "run", wraps=release.run, **kwargs) as commands, \
                patch.object(release, "wait_for_health") as health:
            release.apply()
        return git, commands, health

    def test_main_merge_with_same_signed_record_never_reaches_compose(self):
        self.sign(1, self.baseline["commit"])
        git, commands, health = self.apply_with_fake_git()
        self.assertEqual(git.call_count, 3)
        self.assertEqual(commands.call_count, 1)
        self.assertEqual(commands.call_args.args[0], "openssl")
        health.assert_not_called()

    def test_changed_record_needs_valid_signature(self):
        self.sign(2, "b" * 40)
        self.candidate.write_text(self.candidate.read_text().replace("b" * 40, "c" * 40))
        with self.assertRaises(subprocess.CalledProcessError):
            self.apply_with_fake_git()
        self.assertFalse((self.state / "attempted.json").exists())

    def test_approved_release_uses_exact_images_and_matching_compose_revision(self):
        self.sign(2, "b" * 40)
        image_pins = {}

        def run_without_docker(*args, **kwargs):
            if args[0] != "docker":
                return release.run_real(*args, **kwargs)
            pins_path = next(path for path in args if isinstance(path, Path) and path.name == "images.json")
            image_pins.update(json.loads(pins_path.read_text()))

        with patch.object(release, "run_real", release.run, create=True):
            git, commands, health = self.apply_with_fake_git(side_effect=run_without_docker)
        git.assert_any_call("fetch", "--quiet", "--no-tags", "origin", "b" * 40)
        health.assert_called_once_with("b" * 40)
        self.assertEqual(release.read_release(self.state / "active.json")["sequence"], 2)
        self.assertEqual(image_pins["services"]["api"]["image"], release.IMAGE_PREFIX + "api@" + self.api)
        self.assertEqual(image_pins["services"]["web"]["image"], release.IMAGE_PREFIX + "web@" + self.web)
        self.assertIn("--no-build", commands.call_args.args)

    def test_replay_or_incomplete_migration_requires_new_approval(self):
        candidate = dict(self.baseline, commit="b" * 40, sequence=2)
        with self.assertRaisesRegex(ValueError, "already attempted"):
            release.next_release(candidate, self.baseline, attempted=candidate)
        with self.assertRaisesRegex(ValueError, "sequence"):
            release.next_release(self.baseline, candidate, attempted=None)


if __name__ == "__main__":
    unittest.main()
