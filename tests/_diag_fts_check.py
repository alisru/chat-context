import py_compile
import unittest


class TestPatchSyntax(unittest.TestCase):
    def test_compile_patched_files(self):
        for p in ("ctx/search_engine.py", "ctx/server.py"):
            py_compile.compile(p, doraise=True)


