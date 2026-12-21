from agentmemory.git_intelligence.js_imports import (
    MAX_FACT_BYTES,
    parse_tsconfig_aliases,
    resolve_ts_alias_targets,
)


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
        ["@/lib/auth", "~utils", "@/components", "src/lib/auth", "./local"],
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
