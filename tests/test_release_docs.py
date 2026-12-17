"""Keep public instructions aligned when main moves to an unpublished version."""

import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_public_installation_examples_match_the_readme_badge():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    badge = re.search(r"badge/PyPI-([0-9.]+(?:rc\d+)?)-", readme)
    assert badge
    version = badge[1]
    assert f"/releases/tag/v{version})" in readme
    for name in ("README.md", "docs/agent-setup.md", "docs/redis-walkthrough.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        pins = re.findall(r"agentmemory-local==([\w.]+)", text)
        assert set(pins) == {version}, name
        if name != "docs/redis-walkthrough.md":
            assert f"https://pypi.org/project/agentmemory-local/{version}/" in text


def test_readme_local_links_exist():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for link in re.findall(r"\]\(([^)]+)\)", readme):
        target = link.partition("#")[0]
        if target and "://" not in target:
            assert (ROOT / target).exists(), link


def test_mcp_registry_manifest_matches_package_and_pypi_readme():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = pyproject["project"]
    manifest = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))

    assert manifest["name"] == "io.github.emirhannavdar/agentmemory"
    assert manifest["version"] == project["version"]
    assert "agentmemory-mcp" in project["scripts"]

    packages = manifest["packages"]
    assert isinstance(packages, list) and len(packages) == 1
    pkg = packages[0]
    assert pkg["registryType"] == "pypi"
    assert pkg["identifier"] == project["name"]
    assert pkg["version"] == project["version"]
    assert pkg["transport"] == {"type": "stdio"}

    pypi_readme = (ROOT / project["readme"]).read_text(encoding="utf-8")
    assert f"<!-- mcp-name: {manifest['name']} -->" in pypi_readme
