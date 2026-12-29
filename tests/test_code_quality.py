import builtins
import symtable
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILTINS = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__package__", "__spec__", "__builtins__"}
TARGETS = sorted((ROOT / "ongaku").glob("*.py")) + [ROOT / "desktop.py", ROOT / "tools" / "stress_test.py"]


class CodeQualityTests(unittest.TestCase):
    def test_no_undefined_global_names(self):
        """Detecta NameError como APP_DIR o run_job que los mocks ocultaban."""
        problems = []
        for path in TARGETS:
            source = path.read_text(encoding="utf-8")
            table = symtable.symtable(source, str(path), "exec")
            module_names = {symbol.get_name() for symbol in table.get_symbols()}
            self._collect_undefined(table, module_names, path.name, problems)
        self.assertEqual(problems, [], f"Nombres globales no definidos: {problems}")

    def _collect_undefined(self, table, module_names, filename, problems):
        for symbol in table.get_symbols():
            name = symbol.get_name()
            if (symbol.is_referenced() and symbol.is_global()
                    and name not in module_names and name not in BUILTINS):
                problems.append(f"{filename}: {table.get_name()}: {name}")
        for child in table.get_children():
            self._collect_undefined(child, module_names, filename, problems)


if __name__ == "__main__":
    unittest.main()
