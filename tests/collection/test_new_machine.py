"""Keep the setup guide in sync without running any host actions."""
import argparse
import os
from pathlib import Path
import re
import select
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from test_c14_channels import LINK, ROOT, links

GUIDE = Path('docs/guides/new-machine.md')


def drain_echo(master):
    """Keep terminal echo from blocking the shell during a paste."""
    try:
        while select.select([master], [], [])[0]:
            if not os.read(master, 4096):
                break
    except OSError:
        # Closing the slave can signal end of input with EIO.
        pass


class Parsed(Exception):
    """Stop after argument validation, before dispatch."""


class NewMachine(unittest.TestCase):
    @unittest.skipUnless(Path('/bin/bash').is_file() and hasattr(os, 'openpty'),
                         'needs /bin/bash and a pseudo-terminal')
    def test_paste_prompts(self):
        guide = (ROOT / GUIDE).read_text(encoding='utf-8')
        blocks = re.findall(r'```sh\n(.*?)```', guide, re.S)
        prompts = [i for i, block in enumerate(blocks) if re.search(r'(?m)^\s*read ', block)]
        self.assertTrue(prompts)
        # Empty PATH keeps a mistyped command from reaching real tools.
        prelude = """
record() { printf '%s\\n' "$@"; }
git() { record git "$@"; }
python3() { record python3 "$@"; }
answer() { record unexpected-command; }
"""
        with tempfile.TemporaryDirectory() as home:
            for index in prompts:
                block = blocks[index]
                with self.subTest(block=block):
                    answers = ['answer ' + name for name in
                               re.findall(r'(?m)^\s*read .* (\w+)$', block)]
                    self.assertTrue(answers)
                    script = prelude + block + '\n'.join(answers) + '\n'
                    # Some blocks only set the arguments for the next preview.
                    if 'REVISION' in block:
                        script += blocks[index + 1]
                    if 'set --' in block:
                        script += 'record "$@"\n'
                    script += 'exit\n'
                    master, slave = os.openpty()
                    reader = threading.Thread(target=drain_echo, args=(master,), daemon=True)
                    try:
                        os.set_blocking(master, False)
                        reader.start()
                        # Line editing on Linux loses text typed ahead of a prompt; a person answers after it.
                        with subprocess.Popen(
                            ['/bin/bash', '--noprofile', '--norc', '--noediting', '-i'],
                            stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            cwd=home, env={'HOME': home, 'PATH': home, 'TERM': 'dumb'},
                            text=True,
                        ) as shell:
                            try:
                                paste = script.encode()
                                self.assertEqual(os.write(master, paste), len(paste), 'Incomplete paste')
                                output, errors = shell.communicate(timeout=5)
                            except subprocess.TimeoutExpired:
                                self.fail('Bash stalled while processing the pasted block for 5 seconds')
                            finally:
                                if shell.poll() is None:
                                    shell.kill()
                    finally:
                        os.close(slave)
                        reader.join(timeout=1)
                        os.close(master)
                    self.assertNotIn('unexpected-command', output)
                    for answer in answers:
                        self.assertIn(answer, output.splitlines(), errors)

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
