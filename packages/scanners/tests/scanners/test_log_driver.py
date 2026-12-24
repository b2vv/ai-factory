"""Contract tests; daemon start acceptance is a separate runtime gate."""
import ast
import os
from pathlib import Path
import unittest
ROOT=Path(os.environ.get('AF_TEST_BASE',str(Path(__file__).resolve().parents[2])))
class LogDriverTests(unittest.TestCase):
    def test_helper_and_updater_create_disable_compression_keep_limits(self):
        shell=(ROOT/'runtime/scanners/scan.sh').read_text()
        commands=[x for x in shell.splitlines() if 'docker create ' in x]
        self.assertEqual(len(commands),3)
        for command in commands:self.assertIn('--log-driver local --log-opt max-size=1m --log-opt max-file=1 --log-opt compress=false',command)
    def test_engine_render_and_inspect_guards_use_exact_log_options(self):
        scanner = (ROOT / 'runtime/scanners/scanner.py').read_text()
        tree = ast.parse(scanner)
        options = [ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Name) and target.id == 'LOG_OPTIONS' for target in node.targets)]
        self.assertEqual(len(options), 1)
        self.assertEqual(options[0], {'max-size': '1m', 'max-file': '1', 'compress': 'false'})
        self.assertIn("'Config': (LOG_OPTIONS,)", scanner)
        helper = (ROOT / 'runtime/scanners/container_helper.py').read_text()
        self.assertIn("'options': s.LOG_OPTIONS", helper)
        self.assertEqual(helper.count('log=True'), 2)

    def test_helper_guard_precedes_start(self):
        shell = (ROOT / 'runtime/scanners/scan.sh').read_text()
        guard = 'verified_helper=$(control_helper_isolation "$FACTORY"'
        self.assertIn(guard, shell)
        self.assertLess(shell.index(guard), shell.index('checked docker start "$cid"'))
        control = (ROOT / 'runtime/scanners/container_control.sh').read_text()
        self.assertIn('owner=token, log=True', control)
