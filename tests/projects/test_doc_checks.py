"""Exercise the isolated read-only checker through its public CLI."""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


TOOL = Path(__file__).resolve().parents[2] / 'tools/doc_checks.py'
INDEX = ('--scope', 'docs', '--index', 'index.md')
A = '[a](docs/a.md)'


class DocChecksTests(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.cwd = Path(holder.name).resolve()
        self.root = self.cwd / 'project'
        self.root.mkdir()

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode() if isinstance(text, str) else text)
        return path

    def command(self, args):
        return subprocess.run([sys.executable, '-I', str(TOOL), *args], cwd=self.cwd,
                              capture_output=True, text=True)

    def check(self, expected, *args, as_json=True):
        result = self.command(['--root', 'project', *args, *(['--json'] if as_json else [])])
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return json.loads(result.stdout) if as_json else result.stdout

    def test_unreferenced_documents_require_an_explicit_index(self):
        self.put('docs/a.md', '[self](a.md)')
        self.put('README.md', '[x](missing.md)')
        self.put('index.md', '# Index')
        self.assertEqual(self.check(0, '--scope', 'docs'), [])
        self.assertEqual(self.check(1, *INDEX), [
            dict(kind='unreferenced', path='docs/a.md', line=1)])

    def test_scope_and_index_defaults(self):
        self.put('README.md', '[A](docs/a.md)')
        self.put('docs/a.md', '[README](../README.md)')
        self.assertEqual(self.check(0), [])
        self.assertEqual(self.check(0, '--scope', 'docs'), [])
        self.assertEqual(self.check(0, '--scope', 'docs', '--index', 'README.md'), [])
        self.check(3, '--scope', 'docs', '--index', 'absent.md')

    def test_directory_syntax_requires_a_directory(self):
        self.put('docs/a.md', '')
        for target in ('docs/a.md/', 'docs/a.md/.', 'docs/a.md%2F'):
            with self.subTest(target=target):
                self.put('index.md', f'[a]({target})')
                self.assertEqual(self.check(1, *INDEX), [
                    dict(kind='unreferenced', path='docs/a.md', line=1),
                    dict(kind='broken-link', path='index.md', line=1, target=target)])
        self.put('index.md', A + ' [dir](docs) [slash](docs/)')
        self.assertEqual(self.check(0, *INDEX), [])
        findings = self.check(3, '--scope', 'docs', '--index', 'index.md/')
        self.assertIn(('incomplete', 'index.md/'), [(f['kind'], f['path']) for f in findings])

    def test_undefined_reference_does_not_consume_inline_link(self):
        self.put('docs/a.md', '')
        self.put('index.md', '[status][A](docs/a.md)\n\n[other]: docs/a.md')
        self.assertEqual(self.check(0, *INDEX), [])
        self.put('index.md', A + ' [status][A](missing.md)\n\n[other]: docs/a.md')
        self.assertEqual(self.check(1, *INDEX), [
            dict(kind='broken-link', path='index.md', line=1, target='missing.md')])
        self.put('index.md', '[x][undefined]\n\n[x]: docs/a.md')
        self.assertEqual(self.check(1, *INDEX), [
            dict(kind='unreferenced', path='docs/a.md', line=1)])

    def test_nested_fences_and_inline_code_block_boundaries(self):
        self.put('docs/a.md', '')
        self.put('index.md', A + '\n\n- ```md\n  [x](bad)\n  ```')
        self.assertEqual(self.check(0, *INDEX), [])
        self.put('index.md', A + '\n\n- ```md\n  text\n  ```\n\n[x](bad)')
        self.assertEqual(self.check(1, *INDEX), [
            dict(kind='broken-link', path='index.md', line=7, target='bad')])
        self.put('index.md', A + '\n\n# `one\n[x](bad)\nend`')
        self.assertEqual(self.check(1, *INDEX), [
            dict(kind='broken-link', path='index.md', line=4, target='bad')])

    def test_reference_title_and_code_label_identity(self):
        self.put('docs/a.md', '')
        for text in ('[unused]: docs/a.md\n  "description [unused]"',
                     '[`one`]\n\n[`two`]: docs/a.md'):
            with self.subTest(text=text):
                self.put('index.md', text)
                self.assertEqual(self.check(1, *INDEX), [
                    dict(kind='unreferenced', path='docs/a.md', line=1)])
        self.put('index.md', '[`two`]\n\n[`two`]: docs/a.md')
        self.assertEqual(self.check(0, *INDEX), [])

    def test_newline_conventions_preserve_reference_uses_and_lines(self):
        self.put('docs/a.md', '')
        for newline in ('\n', '\r\n', '\r'):
            with self.subTest(newline=newline):
                self.put('index.md', newline.join(('[a]', '', '[a]: docs/a.md', '')))
                self.assertEqual(self.check(0, *INDEX), [])
                self.put('index.md', newline.join((A, '', '[b](bad)', '')))
                self.assertEqual(self.check(1, *INDEX), [
                    dict(kind='broken-link', path='index.md', line=3, target='bad')])

    def test_root_parent_components_check_every_hop(self):
        self.put('docs/a.md', '')
        self.put('index.md', A)
        self.assertEqual(self.check(0, *INDEX), [])
        result = self.command(['--root', 'project/docs/..', *INDEX, '--json'])
        self.assertEqual((result.returncode, json.loads(result.stdout)), (0, []))
        (self.root / 'alias').symlink_to('docs', target_is_directory=True)
        result = self.command(['--root', 'project/alias/..', *INDEX])
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)

    def test_single_file_paragraph_repetition_is_clean(self):
        self.put('index.md', A)
        self.put('docs/a.md', (' '.join(['word'] * 40) + '\n\n') * 2)
        self.assertEqual(self.check(0, *INDEX), [])

    def test_explicit_index_broken_links_and_leaf_case(self):
        self.put('docs/a.md', '')
        self.put('index.md', A + ' [x](missing.md)')
        self.assertEqual(self.check(1, *INDEX), [
            dict(kind='broken-link', path='index.md', line=1, target='missing.md')])
        self.put('index.md', A + ' [x](docs/A.md)')
        self.assertEqual(self.check(1, *INDEX), [
            dict(kind='broken-link', path='index.md', line=1, target='docs/A.md')])
        # Keep the case mutation observable even where stat itself is case sensitive.
        checker = runpy.run_path(str(TOOL))
        actual_stat = Path.stat
        actual = self.root / 'docs/a.md'
        wrong_case = self.root / 'docs/A.md'

        def case_insensitive_stat(path, *args, **kwargs):
            return actual_stat(actual if path == wrong_case else path, *args, **kwargs)

        with patch.object(Path, 'stat', case_insensitive_stat):
            with self.assertRaises(FileNotFoundError):
                checker['link_target'](self.root, 'index.md', 'docs/A.md')

    def test_missing_scope_is_incomplete_with_other_valid_scope(self):
        self.put('docs/a.md', '')
        self.put('index.md', A)
        self.assertEqual(self.check(3, *INDEX, '--scope', 'absent'), [
            dict(kind='incomplete', path='absent', line=1, detail='scope directory unavailable')])

    def test_links_exact_case_suffixes_directories_and_code(self):
        self.put('README.md', '[Doc](docs/A.md)')
        self.put('docs/A.md', '[dir](../other) [slash](../other/) [a](../other/A%23B%3F.md?q#f)\n'
                 '[case](../Other/A%23B%3F.md) [missing](../other/missing.md)\n'
                 '`[inline](missing.md)` [local](#anchor) [web](https://example.org/x)\n'
                 '> ~~~md\n> [quoted](missing.md)\n> ~~~\n'
                 '```md\n[block](missing.md)\n```\n'
                 '[once](../other/encoded%2523.md)')
        self.put('other/A#B?.md', '')
        self.put('other/encoded%23.md', '')
        args = ('--scope', 'docs', '--scope', './docs/', '--index', 'README.md',
                '--index', './README.md')
        findings = self.check(1, *args)
        self.assertEqual([(f['kind'], f['path'], f['line']) for f in findings],
                         [('broken-link', 'docs/A.md', 2)] * 2)
        self.assertEqual(findings, self.check(1, *args))
        self.assertIn('docs/A.md:2', self.check(1, *args, as_json=False))

    def test_reference_use_requires_real_cross_document_link(self):
        self.put('docs/a.md', '[self](a.md)\n[Unused]: b.md\n'
                 '[full][ISSUE   label] [Collapsed][] [Shortcut]\n'
                 '[issue label]: c.md\n[collapsed]: d.md\n[shortcut]: e.md\n'
                 '`[Unused]` [unused](c.md) \\[Unused] [other][undefined]\n'
                 '[other]: b.md\n[never-used]: missing.md\n')
        for name in ('b', 'c', 'd', 'e'):
            self.put(f'docs/{name}.md', '[A](a.md)')
        self.assertEqual(self.check(1, '--scope', 'docs', '--index', 'docs/a.md'), [
            dict(kind='unreferenced', path='docs/b.md', line=1)])

    def test_duplicate_threshold_case_and_inline_literals(self):
        base = ' '.join(f'word{i}' for i in range(39))
        self.put('README.md', '[A](docs/a.md) [B](docs/b.md)')
        self.put('docs/a.md', f'# A\n\n{base} `ONE`\n\n{base}\n\n~~~\n{base} fenced\n~~~\n')
        other = self.put('docs/b.md', f'{base} `TWO`\n\n{base}\n\n~~~\n{base} fenced\n~~~\n')
        args = ('--scope', 'docs', '--index', 'README.md')
        self.assertEqual(self.check(0, *args), [])
        other.write_text(f'{base.upper()} `ONE`\n\n{base}\n')
        self.assertEqual(self.check(0, *args), [])
        other.write_text(f'{base.replace(" ", "  ", 1)}\n`ONE`\n')
        findings = self.check(1, *args)
        self.assertEqual([(f['path'], f['line'], f['kind']) for f in findings], [
            ('docs/a.md', 3, 'duplicate-paragraph'), ('docs/b.md', 1, 'duplicate-paragraph')])
        self.assertEqual(self.check(0, *args, '--min-words', '41'), [])

    def test_incomplete_inputs_and_usage(self):
        self.assertEqual(self.command([]).returncode, 2)
        self.check(2, '--scope', '../outside', as_json=False)
        self.check(2, '--index', '/outside.md', as_json=False)
        self.check(2, '--min-words', '0', as_json=False)
        self.check(3)
        self.check(3, '--scope', 'missing')
        self.put('docs/a.md', b'\xff')
        self.check(3)
        self.put('docs/a.md', b'x' * (2 * 1024 * 1024 + 1))
        self.check(3)
        self.put('docs/a.md', 'valid')
        self.check(3, '--scope', 'docs/a.md')
        self.check(3, '--index', 'docs')
        os.mkfifo(self.root / 'docs/pipe.md')
        self.check(3)

    def test_symlinks_and_decoded_escape(self):
        outside = self.cwd / 'outside'
        outside.mkdir()
        (outside / 'readme.md').write_bytes(b'\xff')
        (self.root / 'alias').symlink_to(outside, target_is_directory=True)
        self.put('docs/a.md', '[A](a.md) [outside](%2e%2e/%2e%2e/outside/readme.md)\n'
                 '[hop](../alias/../docs/a.md)')
        self.check(2, '--scope', 'alias', as_json=False)
        self.check(2, '--index', 'alias/readme.md', as_json=False)
        found = self.check(1, '--scope', 'docs')
        self.assertEqual([f['kind'] for f in found], ['broken-link', 'broken-link'])
        (self.root / 'docs/symlink.md').symlink_to(outside / 'readme.md')
        self.check(3, '--scope', 'docs')

    def test_read_only_and_repeatable(self):
        self.put('docs/a.md', '[B](b.md)')
        self.put('docs/b.md', '[A](a.md)')
        # Use a fresh copy so any bytecode write by isolated imports is observable.
        for name in ('doc_checks.py', 'task_archive.py'):
            shutil.copyfile(TOOL.with_name(name), self.cwd / name)

        def snapshot():
            return {p.relative_to(self.cwd): (p.stat().st_mtime_ns, p.read_bytes())
                    for p in self.cwd.rglob('*') if p.is_file()}

        before = snapshot()
        args = [sys.executable, '-I', str(self.cwd / TOOL.name), '--root', 'project', '--json']
        first = subprocess.run(args, cwd=self.cwd, capture_output=True)
        second = subprocess.run(args, cwd=self.cwd, capture_output=True)
        self.assertEqual((first.returncode, second.returncode), (0, 0))
        self.assertEqual(first.stdout, second.stdout)
        self.assertEqual(before, snapshot())


if __name__ == '__main__':
    unittest.main()
