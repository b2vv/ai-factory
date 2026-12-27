"""Keep the setup guide in sync without running any host actions."""
import argparse
from pathlib import Path
import re
import shlex
import sys
import unittest
from unittest.mock import patch

from test_c14_channels import LINK, ROOT, links

GUIDE = Path('docs/guides/new-machine.md')


class Parsed(Exception):
    """Stop after argument validation, before dispatch."""


class NewMachine(unittest.TestCase):
    def test_commands(self):
        with patch.object(sys, 'path', [str(ROOT / 'tools'), *sys.path]):
            import bootstrap_host
            import kit
            import projects

        parse = argparse.ArgumentParser.parse_args

        def validate(parser, *args, **kwargs):
            parse(parser, *args, **kwargs)
            raise Parsed

        seen = set()
        inputs = []
        guide = (ROOT / GUIDE).read_text(encoding='utf-8')
        with patch.object(argparse.ArgumentParser, 'parse_args', validate):
            for block in re.findall(r'```[^\n]*\n(.*?)```', guide, re.S):
                for line in block.replace('\\\n', ' ').splitlines():
                    words = shlex.split(line, comments=True)
                    if words[:2] == ['set', '--']:
                        inputs = words[2:]
                        continue
                    for i, word in enumerate(words):
                        script = Path(word).name
                        if script not in ('bootstrap_host.py', 'kit.py'):
                            continue
                        args = words[i + 1:]
                        if '$@' in args:
                            at = args.index('$@')
                            args[at:at + 1] = inputs
                        with self.subTest(command=line), self.assertRaises(Parsed):
                            if script == 'bootstrap_host.py':
                                bootstrap_host.main(args)
                            elif args[0] == 'project':
                                projects.main(args[1:])
                            else:
                                with patch.object(sys, 'argv', [script, *args]):
                                    kit.main()
                        seen.add((script, args[0]))
        self.assertIn(('bootstrap_host.py', 'setup'), seen)
        self.assertIn(('bootstrap_host.py', 'check'), seen)
        self.assertIn(('kit.py', 'project'), seen)
        self.assertIn(('kit.py', 'rollback'), seen)

    def test_links(self):
        text = (ROOT / GUIDE).read_text(encoding='utf-8')
        for url in LINK.findall(text):
            if '://' in url:
                continue
            path, _, anchor = url.partition('#')
            # The shared checker expects a file path even for local fragments.
            target = GUIDE.parent / (path or GUIDE.name)
            reference = text if path else f'[local]({GUIDE.name}#{anchor})'
            with self.subTest(url=url):
                self.assertTrue(links(reference, GUIDE, target, anchor))
