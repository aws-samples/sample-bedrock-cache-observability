"""Check that the documented dashboard archive imports its shared validator."""

from pathlib import Path
import re
import subprocess
import sys
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]


def test_manual_dashboard_archive_imports_without_the_source_tree(tmp_path):
    readme = (ROOT / "README.md").read_text()
    command = re.search(r"\(cd src && zip \.\./dist/generator\.zip (.*?)\)", readme, re.S)
    assert command, "Manual dashboard packaging command is missing"
    filenames = re.findall(r"bedrock_cache_monitor/\w+\.py", command.group(1))
    archive = tmp_path / "generator.zip"
    with ZipFile(archive, "w") as package:
        for filename in filenames:
            package.write(ROOT / "src" / filename, filename)

    result = subprocess.run([
        sys.executable, "-I", "-c",
        "import sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from bedrock_cache_monitor import dashboard_generator, bedrock_log_processor\n"
        "assert dashboard_generator.__file__.startswith(sys.argv[1])\n"
        "assert bedrock_log_processor.__file__.startswith(sys.argv[1])\n"
        "body = dashboard_generator.build_dashboard_body(['model'], ['safe-team'])\n"
        "assert body['widgets']\n",
        str(archive),
    ], cwd=tmp_path, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
