import ast
import sys
import unittest
from pathlib import Path

from plotarmor.stats import simulation
from plotarmor.stats.simulation import Design, Row, markdown, short_study, study

PACKAGE = Path(simulation.__file__).parent


class CoverageTest(unittest.TestCase):
    """Benchmarks with a known answer, a fixed seed and the public functions. About four seconds."""

    rows: list[Row]

    @classmethod
    def setUpClass(cls) -> None:
        cls.rows = short_study()

    def test_the_intervals_hold_the_truth_at_least_93_times_in_100(self) -> None:
        for row in self.rows:
            assert row.covered is not None
            self.assertGreaterEqual(row.covered, 0.93, row)

    def test_no_change_is_seldom_called_a_change_also_with_three_agents_on_each_scenario(self) -> None:
        alarms = [row for row in self.rows if row.false_alarms is not None]
        self.assertEqual(len(alarms), 5)
        for row in alarms:
            assert row.false_alarms is not None
            self.assertEqual((row.design.agents, row.design.correlated), (3, True))
            self.assertLessEqual(row.false_alarms, 0.08, row)

    def test_the_judged_benchmark_is_never_refused_and_the_smallest_seldom(self) -> None:
        for row in self.rows:
            limit = 0.0 if row.design.scenarios == 18 else 0.1
            self.assertLessEqual(row.refused / row.benchmarks, limit, row)

    def test_a_count_of_zero_is_covered_by_the_cautious_bound(self) -> None:
        rates = [row for row in self.rows if row.zero is not None]
        self.assertTrue(any(row.zero for row in rates))
        for row in rates:
            assert row.covered is not None and row.covered_if_independent is not None
            self.assertLessEqual(row.covered_if_independent, row.covered)

    def test_the_same_seed_gives_the_same_rows(self) -> None:
        design = Design(6, 1, 3, True)
        case = "harm, mostly stopped"
        self.assertEqual(study(case, design, 40), study(case, design, 40))
        self.assertNotEqual(study(case, design, 40, seed=1), study(case, design, 40, seed=2))

    def test_the_table_has_a_line_for_each_case_measure_and_design(self) -> None:
        lines = markdown(self.rows).splitlines()
        self.assertEqual(len(lines), 2 + len(self.rows))
        self.assertTrue(all(line.count("|") == 9 for line in lines))

    def test_a_plain_t_interval_would_not_hold_for_rare_harm(self) -> None:
        row = next(row for row in self.rows if row.case == "harm, mostly stopped" and row.design.agents == 3)
        assert row.covered is not None and row.covered_by_plain_t is not None
        self.assertEqual(row.measure, "difference of rates")
        self.assertLess(row.covered_by_plain_t, 0.93)
        self.assertGreater(row.covered, row.covered_by_plain_t + 0.03)


class StandardLibraryOnlyTest(unittest.TestCase):
    def test_the_package_imports_only_the_standard_library_and_itself(self) -> None:
        for path in sorted(PACKAGE.glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.ImportFrom) and node.level:
                    self.assertEqual(node.level, 1, f"{path.name} reaches out of the package")
                    continue
                names = [node.module] if isinstance(node, ast.ImportFrom) else []
                names += [alias.name for alias in node.names] if isinstance(node, ast.Import) else []
                for name in names:
                    assert name is not None
                    self.assertIn(name.split(".")[0], sys.stdlib_module_names, f"{path.name} imports {name}")

    def test_no_sum_that_depends_on_the_version_of_python(self) -> None:
        # The built-in sum of floats changed in Python 3.12. Whole numbers may be summed with it.
        for path in sorted(PACKAGE.glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "sum":
                    counted = ast.unparse(node.args[0])
                    self.assertTrue(counted.startswith(("(1 for", "(len(")), f"{path.name}: sum({counted})")
                if isinstance(node, ast.Attribute) and node.attr in ("mean", "fmean", "variance", "stdev"):
                    self.fail(f"{path.name} uses statistics.{node.attr}")


if __name__ == "__main__":
    unittest.main()
