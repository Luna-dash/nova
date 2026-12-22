import contextlib
import io
import json
import os
import tempfile
import unittest

from todo.cli import main


def run(argv, store):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = main(argv, store)
    return code, out.getvalue()


class CliTests(unittest.TestCase):
    def setUp(self):
        fd, self.store = tempfile.mkstemp(suffix='.json')
        os.close(fd)
        os.remove(self.store)

    def tearDown(self):
        if os.path.exists(self.store):
            os.remove(self.store)

    def test_add_list_done(self):
        self.assertEqual(run(['add', 'a'], self.store), (0, 'added 1\n'))
        run(['add', 'b'], self.store)
        run(['done', '1'], self.store)
        self.assertEqual(run(['list'], self.store)[1], '1. [x] a\n2. [ ] b\n')

    def test_storage_format(self):
        run(['add', 'a'], self.store)
        with open(self.store, encoding='utf-8') as f:
            self.assertEqual(json.load(f)['tasks'][0]['title'], 'a')


if __name__ == '__main__':
    unittest.main()
