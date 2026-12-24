import json
import subprocess

import pytest

from agentmemory.dashboard.data import Dashboard
from agentmemory.git_intelligence import snapshots
from agentmemory.git_intelligence.architecture.service import analyze
from agentmemory.git_intelligence.js_imports import (
    MAX_FACT_BYTES,
    parse_tsconfig_aliases,
    resolve_ts_alias_targets,
)
from agentmemory.git_intelligence.service import scan
from agentmemory.project import resolve_git_project


def _git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _put(root, rel_path, content):
    full = root / rel_path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(content, encoding="utf-8")


def _commit(root, msg):
    _git(root, "add", ".")
    _git(root, "commit", "-m", msg)


def _by_kind(report, kind):
    return [item for item in report.get("items", []) if item.get("kind") == kind]


def test_parse_tsconfig_jsonc_and_resolve_aliases():
    tsconfig_text = """
    {
      // JSONC line comment
      "compilerOptions": {
        "baseUrl": ".",
        /* block comment */
        "paths": {
          "@/*": ["src/*",],
          "~utils": ["src/shared/utils.ts",],
        },
      },
    }
    """
    parsed = parse_tsconfig_aliases("tsconfig.json", tsconfig_text)
    assert parsed["base_url"] == "."
    assert parsed["paths"] == {"@/*": ["src/*"], "~utils": ["src/shared/utils.ts"]}
    assert "limitation" not in parsed

    js_packages = {
        "src/lib/auth.ts": ".",
        "src/shared/utils.ts": ".",
        "src/components/index.tsx": ".",
    }
    resolved = resolve_ts_alias_targets(
        ["@/lib/auth", "~utils", "@/components", "src/lib/auth", "@acme/sdk", "./local"],
        parsed,
        ".",
        js_packages,
    )
    assert resolved == [
        ("@/lib/auth", ["src/lib/auth.ts"]),
        ("~utils", ["src/shared/utils.ts"]),
        ("@/components", ["src/components/index.tsx"]),
        ("src/lib/auth", ["src/lib/auth.ts"]),
    ]


def test_overlapping_wildcard_most_specific_match_wins():
    tsconfig_text = json.dumps(
        {
            "compilerOptions": {
                "baseUrl": ".",
                "paths": {
                    "@/*": ["src/*"],
                    "@/components/*": ["src/ui/*"],
                },
            }
        }
    )
    parsed = parse_tsconfig_aliases("tsconfig.json", tsconfig_text)
    js_packages = {
        "src/components/button.ts": ".",
        "src/ui/button.ts": ".",
        "src/lib/date.ts": ".",
    }
    resolved = resolve_ts_alias_targets(
        ["@/components/button", "@/lib/date"],
        parsed,
        ".",
        js_packages,
    )
    assert resolved == [
        ("@/components/button", ["src/ui/button.ts"]),
        ("@/lib/date", ["src/lib/date.ts"]),
    ]


def test_parse_tsconfig_rejects_escape_and_reports_limitations():
    bad = '{"extends": "./base.json", "compilerOptions": {"baseUrl": "../../../etc", "paths": {"@/*": ["../../../secret/*"]}}}'
    parsed = parse_tsconfig_aliases("apps/web/tsconfig.json", bad)
    assert parsed["base_url"] is None
    assert parsed["paths"] == {}
    assert "extends" in parsed["limitation"]
    assert "escaping" in parsed["limitation"]

    oversized = " " * (MAX_FACT_BYTES + 10)
    assert "exceeds size limit" in parse_tsconfig_aliases("tsconfig.json", oversized)["limitation"]
    assert "Malformed" in parse_tsconfig_aliases("tsconfig.json", "{broken")["limitation"]


@pytest.fixture
def ts_project(tmp_path):
    root = tmp_path / "ts-repo"
    root.mkdir()
    _git(root, "init")
    _git(root, "config", "user.email", "dev@example.com")
    _git(root, "config", "user.name", "Dev")
    scope = resolve_git_project(root)
    return Dashboard(root, scope, tmp_path / "memory.db")


def test_e2e_scan_and_architecture_tsconfig_cycle_external_scope_and_wildcard(ts_project, monkeypatch):
    root = ts_project.directory
    _put(
        root,
        "package.json",
        json.dumps({"name": "web", "dependencies": {"@acme/sdk": "^1.0.0"}}) + "\n",
    )
    _put(
        root,
        "tsconfig.json",
        """{
          // Committed JSONC tsconfig with overlapping wildcards
          "compilerOptions": {
            "baseUrl": ".",
            "paths": {
              "@/*": ["src/*",],
              "@/components/*": ["src/ui/*",],
            },
          },
        }
        """,
    )
    _put(
        root,
        "src/a.ts",
        "import { b } from '@/b';\n"
        "import { sdk } from '@acme/sdk';\n"
        "import { Button } from '@/components/button';\n"
        "export const a = () => [b, sdk, Button];\n",
    )
    _put(root, "src/b.ts", "import { a } from '@/a';\nexport const b = () => a;\n")
    _put(root, "src/ui/button.ts", "export const Button = 'ui-button';\n")
    _put(root, "src/components/button.ts", "export const Button = 'fallback-button';\n")
    _commit(root, "feat: add tsconfig alias cycle and overlapping wildcard")

    scan(ts_project)
    report = analyze(ts_project)
    assert report["state"] == "current"

    edges = {(e["source"], e["target"]): e for e in _by_kind(report, "module_edge")}
    assert ("src/a.ts", "src/b.ts") in edges
    assert ("src/b.ts", "src/a.ts") in edges
    assert edges[("src/a.ts", "src/b.ts")]["via"] == "tsconfig_alias"
    assert edges[("src/b.ts", "src/a.ts")]["via"] == "tsconfig_alias"

    # Overlapping wildcard resolves @/components/button to src/ui/button.ts, not src/components/button.ts.
    assert ("src/a.ts", "src/ui/button.ts") in edges
    assert ("src/a.ts", "src/components/button.ts") not in edges

    # End-to-end cycle detection through @/a and @/b.
    assert report["summary"]["has_cycles"] is True
    mod_cycles = [c for c in _by_kind(report, "cycle") if c["scope"] == "module"]
    assert any(set(c["nodes"]) == {"src/a.ts", "src/b.ts"} for c in mod_cycles)

    # Unmatched scoped npm import @acme/sdk stays external (not unresolved and no internal edge).
    unresolved = [u for u in _by_kind(report, "unresolved") if u["scope"] == "module"]
    assert all(u["target"] != "@acme/sdk" for u in unresolved)

    # Legacy FORMAT = 12 snapshot is flagged stale under FORMAT = 13 without mutating the DB on read.
    with monkeypatch.context() as legacy:
        legacy.setattr(snapshots, "FORMAT", 12)
        scan(ts_project)
    before = ts_project.database.read_bytes()
    assert analyze(ts_project)["state"] == "stale"
    assert ts_project.database.read_bytes() == before

    # Invalid/unsupported tsconfig.json propagates incomplete coverage in scan and architecture.
    _put(root, "tsconfig.json", '{"extends": "./base.json", "compilerOptions": {"paths": {"@/*": ["src/*"]}}}\n')
    _commit(root, "chore: add unsupported extends to tsconfig")
    scan(ts_project)
    partial_extends = analyze(ts_project)
    assert partial_extends["state"] == "partial"
    assert partial_extends["summary"]["cycles_incomplete"] is True

    _put(root, "tsconfig.json", "{ malformed json")
    _commit(root, "chore: break tsconfig json")
    scan(ts_project)
    partial_broken = analyze(ts_project)
    assert partial_broken["state"] == "partial"
    assert partial_broken["summary"]["cycles_incomplete"] is True


def test_intermediate_ancestor_tsconfig_wins_over_root_and_missing_alias_is_unresolved(ts_project):
    root = ts_project.directory
    _put(root, "package.json", json.dumps({"name": "monorepo", "workspaces": ["apps/*"]}) + "\n")
    _put(
        root,
        "apps/web/package.json",
        json.dumps({"name": "web", "dependencies": {"@acme/sdk": "^1.0.0"}}) + "\n",
    )
    # Root tsconfig points @/* to a decoy directory; intermediate apps/tsconfig.json points to web/src/*.
    _put(
        root,
        "tsconfig.json",
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["apps/web/decoy/*"]}}}) + "\n",
    )
    _put(
        root,
        "apps/tsconfig.json",
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["web/src/*"]}}}) + "\n",
    )
    _put(root, "apps/web/decoy/b.ts", "export const b = 'decoy';\n")
    _put(
        root,
        "apps/web/src/a.ts",
        "import { b } from '@/b';\n"
        "import { missing } from '@/missing';\n"
        "import { sdk } from '@acme/sdk';\n"
        "export const a = () => [b, missing, sdk];\n",
    )
    _put(root, "apps/web/src/b.ts", "import { a } from './a';\nexport const b = () => a;\n")
    _commit(root, "feat: add intermediate apps/tsconfig.json, cycle, missing alias, and external scope")

    scan(ts_project)
    report = analyze(ts_project)
    assert report["state"] == "current"

    edges = {(e["source"], e["target"]): e for e in _by_kind(report, "module_edge")}
    assert ("apps/web/src/a.ts", "apps/web/src/b.ts") in edges
    assert edges[("apps/web/src/a.ts", "apps/web/src/b.ts")]["via"] == "tsconfig_alias"
    assert ("apps/web/src/a.ts", "apps/web/decoy/b.ts") not in edges

    # Two-node cycle a.ts <-> b.ts is detected via apps/tsconfig.json.
    assert report["summary"]["has_cycles"] is True
    mod_cycles = [c for c in _by_kind(report, "cycle") if c["scope"] == "module"]
    assert any(set(c["nodes"]) == {"apps/web/src/a.ts", "apps/web/src/b.ts"} for c in mod_cycles)

    # Mapped-but-missing '@/missing' is reported as unresolved (missing target), while '@acme/sdk' stays external.
    unresolved = [u for u in _by_kind(report, "unresolved") if u["scope"] == "module"]
    assert [(u["path"], u["target"]) for u in unresolved] == [("apps/web/src/a.ts", "@/missing")]
    assert "not found" in unresolved[0]["reason"].lower()
    assert "candidates" not in unresolved[0]


def test_selected_mapping_does_not_fall_through_to_broader_wildcard(ts_project):
    root = ts_project.directory
    _put(root, "package.json", json.dumps({"name": "web"}) + "\n")
    _put(
        root,
        "tsconfig.json",
        json.dumps(
            {
                "compilerOptions": {
                    "baseUrl": ".",
                    "paths": {
                        "@/foo": ["missing/exact"],
                        "@/components/*": ["src/missing/*", "src/fallback/*"],
                        "@/*": ["src/*"],
                    },
                }
            }
        )
        + "\n",
    )
    _put(
        root,
        "src/app.ts",
        "import { foo } from '@/foo';\n"
        "import { button } from '@/components/button';\n"
        "import { card } from '@/components/card';\n"
        "import { bar } from '@/bar';\n"
        "export const app = () => [foo, button, card, bar];\n",
    )
    # Present under broader '@/*' targets, but must NOT be matched by missing exact or more-specific rules.
    _put(root, "src/foo.ts", "export const foo = 'broader-foo';\n")
    _put(root, "src/components/button.ts", "export const button = 'broader-button';\n")
    # Present under second fallback target within the selected '@/components/*' mapping.
    _put(root, "src/fallback/card.ts", "export const card = 'fallback-card';\n")
    # Present under '@/*' when no more-specific rule matches.
    _put(root, "src/bar.ts", "export const bar = 'bar';\n")
    _commit(root, "feat: add exact and more-specific wildcard missing targets with broader wildcard")

    scan(ts_project)
    before = ts_project.database.read_bytes()
    report = analyze(ts_project)
    assert ts_project.database.read_bytes() == before
    assert report["state"] == "current"

    edges = {(e["source"], e["target"]): e for e in _by_kind(report, "module_edge")}
    # Fallback within the selected mapping and unmatched broader wildcard both resolve.
    assert ("src/app.ts", "src/fallback/card.ts") in edges
    assert edges[("src/app.ts", "src/fallback/card.ts")]["via"] == "tsconfig_alias"
    assert ("src/app.ts", "src/bar.ts") in edges
    assert edges[("src/app.ts", "src/bar.ts")]["via"] == "tsconfig_alias"

    # Neither the missing exact rule nor the missing more-specific wildcard falls through to '@/*'.
    assert ("src/app.ts", "src/foo.ts") not in edges
    assert ("src/app.ts", "src/components/button.ts") not in edges

    unresolved = [u for u in _by_kind(report, "unresolved") if u["scope"] == "module"]
    assert [(u["path"], u["target"]) for u in unresolved] == [
        ("src/app.ts", "@/components/button"),
        ("src/app.ts", "@/foo"),
    ]
    assert all("not found" in u["reason"].lower() for u in unresolved)


def test_bare_wildcard_target_with_base_url_resolves_in_scan_and_graph(ts_project):
    root = ts_project.directory
    tsconfig_text = (
        json.dumps(
            {
                "compilerOptions": {
                    "baseUrl": "src",
                    "paths": {
                        "@/*": ["*"],
                    },
                }
            }
        )
        + "\n"
    )
    parsed = parse_tsconfig_aliases("tsconfig.json", tsconfig_text)
    assert parsed["base_url"] == "src"
    assert parsed["paths"] == {"@/*": ["src/*"]}

    _put(root, "package.json", json.dumps({"name": "web"}) + "\n")
    _put(root, "tsconfig.json", tsconfig_text)
    _put(root, "src/index.ts", "import { foo } from '@/foo';\nexport const main = () => foo;\n")
    _put(root, "src/foo.ts", "export const foo = 'ok';\n")
    _commit(root, "feat: map @/* to bare wildcard under baseUrl src")

    scan(ts_project)
    before = ts_project.database.read_bytes()
    report = analyze(ts_project)
    assert ts_project.database.read_bytes() == before
    assert report["state"] == "current"

    edges = {(e["source"], e["target"]): e for e in _by_kind(report, "module_edge")}
    assert ("src/index.ts", "src/foo.ts") in edges
    assert edges[("src/index.ts", "src/foo.ts")]["via"] == "tsconfig_alias"
    assert [u for u in _by_kind(report, "unresolved") if u["scope"] == "module"] == []
