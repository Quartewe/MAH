import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from agent_modules import ROOT


class ConfigFileLookupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        utils = ModuleType("lookup_test_utils")
        utils.proj_path = SimpleNamespace(CONFIG_FILE="unused", CHAR_FILE="unused")
        utils.logger = Mock()
        spec = importlib.util.spec_from_file_location(
            "lookup_test_utils.data_io", ROOT / "agent/utils/data_io.py")
        module = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {utils.__name__: utils}):
            spec.loader.exec_module(module)
        cls.find = staticmethod(module.IOUtils.find_target_files)

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def write_config(self, relative_path, value):
        path = self.root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"team": value}), encoding="utf-8")

    def test_brackets_select_only_the_literal_file(self):
        self.write_config("first/team1.json", "other")
        self.assertIsNone(self.find(self.root, "team[1].json"))
        self.write_config("second/team[1].json", "wanted")
        self.assertEqual(self.find(self.root, "team[1].json"), {"team": "wanted"})
        self.write_config("third/team[1].json", "duplicate")
        self.assertIsNone(self.find(self.root, "team[1].json"))

    def test_wildcards_do_not_select_other_files(self):
        self.write_config("nested/team1.json", "other")
        for name in ("team?.json", "team*.json", "team[0-9].json"):
            with self.subTest(name=name):
                self.assertIsNone(self.find(self.root, name))

    @unittest.skipIf(os.name == "nt", "Windows does not allow * or ? in filenames")
    def test_literal_star_and_question_mark_in_posix_filenames(self):
        self.write_config("team1.json", "other")
        for name in ("team?.json", "team*.json"):
            with self.subTest(name=name):
                self.write_config("nested/" + name, name)
                self.assertEqual(self.find(self.root, name), {"team": name})

    def test_case_follows_the_filesystem_rules(self):
        self.write_config("nested/Team.json", "mixed case")
        # POSIX volumes can also be case-insensitive, including the macOS CI runner.
        case_insensitive = (self.root / "nested/team.json").is_file()
        expected = {"team": "mixed case"} if case_insensitive else None
        self.assertEqual(self.find(self.root, "team.json"), expected)

    def test_directory_with_same_name_is_not_a_second_config(self):
        self.write_config("nested/team.json", "only file")
        (self.root / "team.json").mkdir()
        self.assertEqual(self.find(self.root, "team.json"), {"team": "only file"})
