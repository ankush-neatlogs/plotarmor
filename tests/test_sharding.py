from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path


class ShardScriptTest(unittest.TestCase):
    def test_shards_partition_all_test_modules(self) -> None:
        root = Path(__file__).parent.parent
        script = root / "scripts" / "shard.py"
        expected = {
            ".".join(path.relative_to(root).with_suffix("").parts)
            for path in (root / "tests").rglob("test*.py")
        }
        shards = []
        for number in range(1, 5):
            result = subprocess.run(
                [sys.executable, str(script), f"{number}/4"],
                cwd=root,
                check=True,
                capture_output=True,
                text=True,
            )
            shards.append(result.stdout.splitlines())

        selected = [module for shard in shards for module in shard]
        self.assertEqual(set(selected), expected)
        self.assertEqual(len(selected), len(expected))
        self.assertTrue(all(shard for shard in shards))


if __name__ == "__main__":
    unittest.main()
