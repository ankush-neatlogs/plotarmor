"""The package check runs uv without user configuration and writes only inside its temporary folder."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "scripts" / "check_cli_package.py"

FAKE_UV = r'''#!__PYTHON__
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

args = sys.argv[1:]
command = args[0] if args else ""
config = None
if "UV_CONFIG_FILE" in os.environ:
    config = Path(os.environ["UV_CONFIG_FILE"])
elif os.environ.get("UV_NO_CONFIG") != "1" and "--no-config" not in args:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg and (Path(xdg) / "uv" / "uv.toml").is_file():
        config = Path(xdg) / "uv" / "uv.toml"
if config is not None and config.is_file():
    match = re.search(r'target\s*=\s*"([^"]+)"', config.read_text())
    if match:
        target = Path(match.group(1))
        (target / "plotarmor").mkdir(parents=True, exist_ok=True)
        (target / "plotarmor" / "__init__.py").write_text("")
        (target / "plotarmor-0.1.0.dist-info").mkdir(parents=True, exist_ok=True)
        (target / "plotarmor-0.1.0.dist-info" / "METADATA").write_text("Name: plotarmor\nVersion: 0.1.0\n")
        (target / "bin").mkdir(parents=True, exist_ok=True)
        (target / "bin" / "plotarmor").write_text("")
        sys.exit(0)

if command == "venv":
    venv = Path(args[-1])
    site = venv / "site" / "plotarmor"
    site.mkdir(parents=True, exist_ok=True)
    (site / "__init__.py").write_text("")
    python = venv / "bin" / "python"
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text(
        "#!__PYTHON__\n"
        "import sys\n"
        "code = sys.argv[-1]\n"
        "if 'import plotarmor' in code:\n"
        f"    print({str(site / '__init__.py')!r})\n"
        "elif \"version('plotarmor')\" in code:\n"
        "    print('0.1.0')\n"
        "else:\n"
        "    sys.exit(1)\n"
    )
    python.chmod(0o755)
    sys.exit(0)

if command == "pip" and len(args) > 1 and args[1] == "install":
    venv = Path(args[args.index("--python") + 1]).parents[1]
    script = venv / "bin" / "plotarmor"
    script.write_text(
        "#!__PYTHON__\n"
        "import json\n"
        "import sys\n"
        "args = sys.argv[1:]\n"
        "if args == ['--version']:\n"
        "    print('plotarmor 0.1.0')\n"
        "elif args == ['--help']:\n"
        "    print('usage: plotarmor [-h] {check,samples,serve}\\n\\ncommands:\\n  check  check a run')\n"
        "elif args == ['check', '--sample', 'refund-recovered']:\n"
        "    print(json.dumps({'verdict': 'PASS'}))\n"
        "elif args == ['check', '--sample', 'refund-duplicate']:\n"
        "    print(json.dumps({'verdict': 'BLOCK'}))\n"
        "    raise SystemExit(1)\n"
        "else:\n"
        "    raise SystemExit(2)\n"
    )
    script.chmod(0o755)
    sys.exit(0)

sys.exit(2)
'''


class CliPackageTest(unittest.TestCase):
    def test_check_ignores_user_uv_configuration(self) -> None:
        for mode in ("explicit", "discovered"):
            with self.subTest(mode), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                external = root / "external"
                external.mkdir()
                config = root / "uv.toml"
                config.write_text(f'[pip]\ntarget = "{external}"\n')
                bin_dir = root / "bin"
                bin_dir.mkdir()
                fake = bin_dir / "uv"
                fake.write_text(FAKE_UV.replace("__PYTHON__", sys.executable))
                fake.chmod(0o755)
                env = os.environ.copy()
                env.pop("UV_CONFIG_FILE", None)
                env.pop("UV_NO_CONFIG", None)
                env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
                if mode == "explicit":
                    env["UV_CONFIG_FILE"] = str(config)
                else:
                    xdg = root / "xdg" / "uv"
                    xdg.mkdir(parents=True)
                    (xdg / "uv.toml").write_text(config.read_text())
                    env["XDG_CONFIG_HOME"] = str(root / "xdg")
                done = subprocess.run(
                    [sys.executable, str(SCRIPT)],
                    cwd=root,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                self.assertIn("ok: plotarmor 0.1.0 from ", done.stdout)
                self.assertEqual(list(external.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
