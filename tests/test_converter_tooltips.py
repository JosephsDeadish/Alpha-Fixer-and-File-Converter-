"""Converter tooltip registry regressions without constructing a Qt window."""

import ast
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


def _module(path):
    return ast.parse((ROOT / path).read_text(encoding="utf-8"))


class ConverterTooltipRegistryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        manager = _module("src/ui/tooltip_manager.py")
        cls.modes = {
            node.target.id: ast.literal_eval(node.value)
            for node in manager.body
            if isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id in {"_NORMAL", "_DUMBED", "_VULGAR"}
        }

    def test_registered_converter_keys_have_nonempty_mode_variants(self):
        converter = _module("src/ui/converter_tool.py")
        tab = next(node for node in converter.body
                   if isinstance(node, ast.ClassDef) and node.name == "ConverterTab")
        register = next(node for node in tab.body
                        if isinstance(node, ast.FunctionDef)
                        and node.name == "register_tooltips")
        keys = [
            ast.literal_eval(node.args[1])
            for node in ast.walk(register)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "register"
        ]
        self.assertTrue(keys)
        self.assertEqual(set(self.modes), {"_NORMAL", "_DUMBED", "_VULGAR"})
        for mode, tips in self.modes.items():
            for key in keys:
                with self.subTest(mode=mode, key=key):
                    self.assertTrue(tips.get(key))
                    self.assertTrue(all(isinstance(tip, str) and tip.strip()
                                        for tip in tips[key]))

    def test_metadata_variants_explain_page_and_format_limits(self):
        for mode, tips in self.modes.items():
            with self.subTest(mode=mode):
                variants = tips["keep_metadata_check"]
                self.assertTrue(any(
                    all(term in tip.lower() for term in
                        ("dpi", "jpeg", "png", "webp", "tiff", "avif", "page 1"))
                    for tip in variants
                ))


if __name__ == "__main__":
    unittest.main()
