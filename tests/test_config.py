"""Unit tests for crewchat.toml handling (run: python -m unittest discover tests)."""
import os
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from crewchat import config  # noqa: E402
from crewchat.hub import Hub  # noqa: E402


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = pathlib.Path(self.tmp.name).resolve()
        self.project = self.base / "game"
        self.project.mkdir()
        (self.base / "game-claude").mkdir()
        (self.base / "game-codex").mkdir()
        (self.base / "unrelated").mkdir()
        os.environ.pop("CREWCHAT_CONFIG", None)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, text):
        path = self.project / config.FILE_NAME
        path.write_text(text, encoding="utf-8")
        return path

    def test_defaults_without_file(self):
        cfg = config.load(start=self.project)
        self.assertIsNone(cfg.source)
        self.assertEqual(self.project, cfg.root)
        self.assertEqual(self.project / ".crewchat", cfg.data_dir)
        self.assertEqual(config.DEFAULT_PORT, cfg.port)

    def test_file_is_found_from_a_subfolder(self):
        path = self.write('[hub]\nport = 9100\n')
        sub = self.project / "src" / "deep"
        sub.mkdir(parents=True)
        cfg = config.load(start=sub)
        self.assertEqual(path, cfg.source)
        self.assertEqual(9100, cfg.port)
        self.assertEqual("http://127.0.0.1:9100", cfg.url)

    def test_paths_are_relative_to_the_file(self):
        self.write('[hub]\ndata_dir = "chatdata"\n[project]\nimage_dirs = ["../unrelated"]\n')
        cfg = config.load(start=self.project)
        self.assertEqual(self.project / "chatdata", cfg.data_dir)
        self.assertIn(self.base / "unrelated", cfg.image_roots())

    def test_agent_checkouts_follow_the_pattern(self):
        cfg = config.load(start=self.project)
        self.assertEqual(self.base / "game-claude", cfg.worktree_of("claude"))
        self.assertEqual(self.project, cfg.worktree_of("gemini"))     # no such folder
        self.assertEqual(self.project, cfg.worktree_of("../evil"))    # not a valid name
        roots = cfg.image_roots()
        self.assertEqual([self.project, self.base / "game-claude", self.base / "game-codex"], roots)

    def test_shared_checkout(self):
        self.write('[project]\nworktree = ""\n')
        cfg = config.load(start=self.project)
        self.assertEqual(self.project, cfg.worktree_of("claude"))
        self.assertEqual([self.project], cfg.image_roots())

    def test_unknown_section_is_an_error(self):
        self.write('[hubb]\nport = 1\n')
        with self.assertRaises(SystemExit):
            config.load(start=self.project)

    def test_relative_image_is_found_in_the_senders_checkout(self):
        (self.base / "game-claude" / "shot.png").write_bytes(b"\x89PNG")
        (self.project / "root.png").write_bytes(b"\x89PNG")
        cfg = config.load(start=self.project)
        cfg.data_dir = self.base / "data"
        hub = Hub(cfg)
        self.assertEqual(self.base / "game-claude" / "shot.png", hub.find_image("shot.png", "claude"))
        self.assertEqual(self.project / "root.png", hub.find_image("root.png", "claude"))
        self.assertIsNone(hub.find_image("shot.png", "codex"))
        self.assertIsNone(hub.find_image(str(self.base / "unrelated" / "x.png"), "claude"))


if __name__ == "__main__":
    unittest.main()
