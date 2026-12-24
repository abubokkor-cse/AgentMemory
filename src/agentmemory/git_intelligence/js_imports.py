"""Bounded, zero-execution static relative and tsconfig alias import parser/resolver for JS/TS files."""

import json
import re
from pathlib import PurePosixPath

from ..secret_filter import SecretDetectedError, reject_secrets
from .reader import safe

JS_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
JS_EXTENSION_SET = frozenset(JS_EXTENSIONS)
_ESM_TS_FALLBACK = {
    ".js": (".ts", ".tsx"),
    ".jsx": (".tsx", ".ts"),
    ".mjs": (".ts",),
    ".cjs": (".ts",),
}
MAX_JS_IMPORTS = 60
MAX_JS_RELATIVE_IMPORTS = 60
MAX_JS_SPEC_CHARS = 240
MAX_JS_SEGMENT_CHARS = 64
MAX_JS_SEGMENTS = 32
MAX_FACT_BYTES = 16384
_FACT_METADATA_RESERVE = 360

_FROM_RE = re.compile(
    r"""\b(?:import|export)\s+(?:type\s+)?"""
    r"""(?:\*\s*(?:as\s+[\w$]+\s+)?|[\w$]+(?:\s*,\s*(?:\{[^;]{0,400}\}|\*\s*as\s+[\w$]+))?|\{[^;]{0,400}\})"""
    r"""\s+from\s*(?P<q>['"])(?P<spec>[^'"\r\n]+)(?P=q)"""
)
_SIDE_EFFECT_RE = re.compile(
    r"""(?:^|[;\r\n])\s*import\s+(?P<q>['"])(?P<spec>[^'"\r\n]+)(?P=q)"""
)
_REQUIRE_RE = re.compile(
    r"""(?<![.\w$])require\s*\(\s*(?P<q>['"])(?P<spec>[^'"\r\n]+)(?P=q)\s*\)"""
)


def _strip_comments_and_templates(text: str) -> str:
    """Linear single-pass comment/template stripper that preserves quoted string literals."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                c = text[i]
                out.append(c)
                if c == "\\" and i + 1 < n:
                    i += 1
                    out.append(text[i])
                elif c == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch == "`":
            out.append(" ")
            i += 1
            while i < n:
                c = text[i]
                if c == "\\" and i + 1 < n:
                    i += 2
                    continue
                if c == "\n":
                    out.append("\n")
                if c == "`":
                    i += 1
                    break
                i += 1
            continue
        if ch == "/" and nxt == "/":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            out.append(" ")
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                if text[i] == "\n":
                    out.append("\n")
                i += 1
            i = min(n, i + 2)
            out.append(" ")
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _is_relative_specifier(spec: str) -> bool:
    return spec in {".", ".."} or spec.startswith("./") or spec.startswith("../")


def _valid_relative_specifier(spec: str) -> bool:
    if (
        not isinstance(spec, str)
        or not 0 < len(spec) <= MAX_JS_SPEC_CHARS
        or not spec.isprintable()
        or any(ch in spec for ch in ("\0", "?", "#", "\\", " ", "\t"))
        or "://" in spec
    ):
        return False
    try:
        reject_secrets(spec)
    except SecretDetectedError:
        return False
    parts = [part for part in spec.split("/") if part and part not in {".", ".."}]
    if len(parts) > MAX_JS_SEGMENTS:
        return False
    return all(len(part) <= MAX_JS_SEGMENT_CHARS and bool(safe(part, MAX_JS_SEGMENT_CHARS)) for part in parts)


def _valid_non_relative_segment(part: str, index: int) -> bool:
    if not part or len(part) > MAX_JS_SEGMENT_CHARS:
        return False
    if index == 0 and part == "@":
        return True
    if index == 0 and part.startswith("@"):
        return bool(safe(part[1:], MAX_JS_SEGMENT_CHARS))
    return bool(safe(part, MAX_JS_SEGMENT_CHARS))


def _valid_non_relative_specifier(spec: str) -> bool:
    if (
        not isinstance(spec, str)
        or not 0 < len(spec) <= MAX_JS_SPEC_CHARS
        or not spec.isprintable()
        or spec.startswith(("/", "\\"))
        or any(ch in spec for ch in ("\0", "?", "\\", " ", "\t"))
        or "://" in spec
    ):
        return False
    try:
        reject_secrets(spec)
    except SecretDetectedError:
        return False
    parts = [part for part in spec.split("/") if part]
    if not parts or len(parts) > MAX_JS_SEGMENTS:
        return False
    return all(_valid_non_relative_segment(part, idx) for idx, part in enumerate(parts))


def js_source(text: str) -> dict:
    """Extract bounded static relative and non-relative imports/exports/require() from JS/TS source."""
    if text.count("\n") > 15000 or len(text) > 192000:
        raise ValueError
    cleaned = _strip_comments_and_templates(text)
    raw_relative: set[str] = set()
    raw_non_relative: set[str] = set()
    for pattern in (_FROM_RE, _SIDE_EFFECT_RE, _REQUIRE_RE):
        for match in pattern.finditer(cleaned):
            spec = match.group("spec")
            if _is_relative_specifier(spec):
                raw_relative.add(spec)
            else:
                raw_non_relative.add(spec)

    valid_relative: list[str] = []
    rejected_relative = 0
    for spec in sorted(raw_relative):
        if _valid_relative_specifier(spec):
            valid_relative.append(spec)
        else:
            rejected_relative += 1

    valid_non_relative: list[str] = []
    rejected_imports = 0
    for spec in sorted(raw_non_relative):
        if _valid_non_relative_specifier(spec):
            valid_non_relative.append(spec)
        else:
            rejected_imports += 1

    base_overhead = len(json.dumps({"imports": [], "relative_imports": []})) + _FACT_METADATA_RESERVE
    remaining = MAX_FACT_BYTES - base_overhead

    kept_relative: list[str] = []
    truncated_relative = 0
    for index, spec in enumerate(valid_relative):
        if len(kept_relative) == MAX_JS_RELATIVE_IMPORTS:
            truncated_relative += len(valid_relative) - index
            break
        cost = len(json.dumps(spec)) + 2
        if cost > remaining:
            truncated_relative += 1
            continue
        remaining -= cost
        kept_relative.append(spec)

    kept_imports: list[str] = []
    truncated_imports = 0
    for index, spec in enumerate(valid_non_relative):
        if len(kept_imports) == MAX_JS_IMPORTS:
            truncated_imports += len(valid_non_relative) - index
            break
        cost = len(json.dumps(spec)) + 2
        if cost > remaining:
            truncated_imports += 1
            continue
        remaining -= cost
        kept_imports.append(spec)

    facts: dict = {}
    if kept_imports:
        facts["imports"] = kept_imports
    if kept_relative:
        facts["relative_imports"] = kept_relative
    if truncated_imports:
        facts["truncated_imports"] = truncated_imports
    if truncated_relative:
        facts["truncated_relative_imports"] = truncated_relative
    if rejected_imports:
        facts["rejected_imports"] = rejected_imports
    if rejected_relative:
        facts["rejected_relative_imports"] = rejected_relative

    notes: list[str] = []
    if truncated_relative:
        notes.append(f"{truncated_relative} relative (limit)")
    if truncated_imports:
        notes.append(f"{truncated_imports} non-relative (limit)")
    if rejected_relative:
        notes.append(f"{rejected_relative} relative (unsupported or rejected)")
    if rejected_imports:
        notes.append(f"{rejected_imports} non-relative (unsupported or rejected)")
    if notes:
        if len(notes) == 1 and truncated_relative:
            facts["limitation"] = f"Import limit reached: omitted {truncated_relative} relative JS/TS imports."
        elif len(notes) == 1 and rejected_relative:
            facts["limitation"] = (
                f"Unsupported or rejected JS/TS imports: omitted {rejected_relative} relative JS/TS imports."
            )
        else:
            facts["limitation"] = "Incomplete JS/TS imports: omitted " + " and ".join(notes) + " JS/TS imports."
    return facts


def _normalize_relative(source_path: str, spec: str) -> str | None:
    parent_parts = list(PurePosixPath(source_path).parent.parts)
    if parent_parts == ["."]:
        parent_parts = []
    parts = list(parent_parts)
    for segment in spec.split("/"):
        if not segment or segment == ".":
            continue
        if segment == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(segment)
    return "/".join(parts)


def resolve_js_relative_targets(
    source_path: str,
    package_root: str,
    specifiers: list,
    js_packages: dict[str, str],
) -> list[tuple[str, list[str]]]:
    """Deterministically resolve relative JS/TS specifiers within the same package."""
    pkg_files = {path for path, pkg in js_packages.items() if pkg == package_root}
    results: list[tuple[str, list[str]]] = []
    for spec in specifiers:
        if not isinstance(spec, str) or not _is_relative_specifier(spec):
            continue
        normalized = _normalize_relative(source_path, spec)
        if normalized is None:
            results.append((spec, []))
            continue
        # Never resolve outside the owning package root.
        if package_root != "." and normalized != package_root and not normalized.startswith(package_root + "/"):
            results.append((spec, []))
            continue

        matches: list[str] = []
        suffix = PurePosixPath(normalized).suffix if normalized else ""
        if suffix in JS_EXTENSION_SET:
            if normalized in pkg_files:
                matches = [normalized]
            else:
                stem = normalized[: -len(suffix)]
                matches = sorted(
                    stem + alt for alt in _ESM_TS_FALLBACK.get(suffix, ()) if (stem + alt) in pkg_files
                )
        else:
            if normalized:
                direct = sorted(
                    f"{normalized}{ext}" for ext in JS_EXTENSIONS if f"{normalized}{ext}" in pkg_files
                )
                if direct:
                    matches = direct
            if not matches:
                prefix = f"{normalized}/" if normalized else ""
                matches = sorted(
                    f"{prefix}index{ext}" for ext in JS_EXTENSIONS if f"{prefix}index{ext}" in pkg_files
                )
        results.append((spec, matches))
    return results


MAX_TSCONFIG_ALIASES = 64
MAX_TSCONFIG_TARGETS_PER_ALIAS = 8


def _strip_jsonc_trailing_commas(text: str) -> str:
    """Linear single-pass removal of trailing commas outside quoted JSON strings."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in ('"', "'"):
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                c = text[i]
                out.append(c)
                if c == "\\" and i + 1 < n:
                    i += 1
                    out.append(text[i])
                elif c == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in ("]", "}"):
                i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _safe_repo_path(base_dir: str, raw_target: str) -> str | None:
    """Normalize a tsconfig path target and reject absolute paths or repo-root escapes."""
    if (
        not isinstance(raw_target, str)
        or not raw_target.strip()
        or raw_target.startswith(("/", "\\"))
        or (len(raw_target) >= 2 and raw_target[1] == ":" and raw_target[0].isalpha())
        or "\\" in raw_target
        or "\0" in raw_target
    ):
        return None
    parts = [p for p in PurePosixPath(base_dir).parts if p and p != "."]
    for seg in raw_target.strip().split("/"):
        if not seg or seg == ".":
            continue
        if seg == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(seg)
    return "/".join(parts) if parts else "."


def _valid_tsconfig_pattern(pattern: str) -> bool:
    if (
        not isinstance(pattern, str)
        or not 0 < len(pattern) <= MAX_JS_SPEC_CHARS
        or not pattern.isprintable()
        or pattern.count("*") > 1
        or any(ch in pattern for ch in ("\0", "\\", " ", "\t"))
        or "://" in pattern
    ):
        return False
    try:
        reject_secrets(pattern)
    except SecretDetectedError:
        return False
    return True


def _valid_raw_target(raw_target: str) -> bool:
    if (
        not isinstance(raw_target, str)
        or not 0 < len(raw_target.strip()) <= MAX_JS_SPEC_CHARS
        or not raw_target.isprintable()
        or raw_target.count("*") > 1
        or raw_target.startswith(("/", "\\"))
        or (len(raw_target) >= 2 and raw_target[1] == ":" and raw_target[0].isalpha())
        or "\\" in raw_target
        or "\0" in raw_target
        or "://" in raw_target
    ):
        return False
    try:
        reject_secrets(raw_target)
    except SecretDetectedError:
        return False
    return True


def tsconfig_source(raw_text: str) -> dict:
    """Parse a committed tsconfig.json blob into path-independent alias facts for blob caching."""
    if len(raw_text.encode("utf-8")) > MAX_FACT_BYTES:
        return {
            "tsconfig_aliases": {"base_url": None, "paths": {}},
            "limitation": "tsconfig.json exceeds size limit.",
        }
    cleaned = _strip_jsonc_trailing_commas(_strip_comments_and_templates(raw_text))
    try:
        doc = json.loads(cleaned)
    except json.JSONDecodeError:
        return {
            "tsconfig_aliases": {"base_url": None, "paths": {}},
            "limitation": "Malformed tsconfig.json.",
        }
    if not isinstance(doc, dict):
        return {
            "tsconfig_aliases": {"base_url": None, "paths": {}},
            "limitation": "tsconfig.json must be a JSON object.",
        }

    limitations: list[str] = []
    if "extends" in doc:
        limitations.append("tsconfig.json extends chains are not followed statically.")

    opts = doc.get("compilerOptions")
    if opts is None:
        opts = {}
    if not isinstance(opts, dict):
        return {
            "tsconfig_aliases": {"base_url": None, "paths": {}},
            "limitation": "Invalid compilerOptions in tsconfig.json.",
        }

    base_url: str | None = None
    if "baseUrl" in opts:
        raw_base = opts.get("baseUrl")
        if not isinstance(raw_base, str) or not _valid_raw_target(raw_base) or "*" in raw_base:
            limitations.append("Rejected baseUrl escaping repository root or using an invalid path.")
        else:
            base_url = raw_base.strip()

    aliases: dict[str, list[str]] = {}
    if "paths" in opts:
        raw_paths = opts.get("paths")
        if not isinstance(raw_paths, dict):
            limitations.append("Invalid compilerOptions.paths in tsconfig.json.")
        else:
            for pattern, targets in sorted(raw_paths.items()):
                if len(aliases) >= MAX_TSCONFIG_ALIASES:
                    limitations.append(f"Alias cap reached ({MAX_TSCONFIG_ALIASES}); remaining paths omitted.")
                    break
                if not _valid_tsconfig_pattern(pattern) or not isinstance(targets, list):
                    limitations.append("Ignored unsupported tsconfig.json paths entry.")
                    continue
                kept_targets: list[str] = []
                for target in targets[:MAX_TSCONFIG_TARGETS_PER_ALIAS]:
                    if not isinstance(target, str) or not _valid_raw_target(target):
                        limitations.append(f"Rejected invalid path target for {pattern}.")
                        continue
                    kept_targets.append(target.strip())
                if len(targets) > MAX_TSCONFIG_TARGETS_PER_ALIAS:
                    limitations.append(f"Target cap reached for {pattern}; extra targets omitted.")
                if kept_targets:
                    aliases[pattern] = kept_targets

    result: dict = {"tsconfig_aliases": {"base_url": base_url, "paths": aliases}}
    if limitations:
        result["limitation"] = " ".join(dict.fromkeys(limitations))
    return result


def rebase_tsconfig_aliases(tsconfig_path: str, raw_aliases: dict, *, existing_limitation: str = "") -> dict:
    """Rebase cached path-independent tsconfig aliases against a specific tsconfig.json path."""
    tsconfig_dir = str(PurePosixPath(tsconfig_path).parent)
    base_dir = "" if tsconfig_dir == "." else tsconfig_dir
    limitations: list[str] = [existing_limitation] if existing_limitation else []

    base_url: str | None = None
    raw_base = raw_aliases.get("base_url")
    if isinstance(raw_base, str):
        safe_base = _safe_repo_path(base_dir, raw_base)
        if safe_base is None:
            limitations.append("Rejected baseUrl escaping repository root or using an absolute path.")
        else:
            base_url = safe_base

    target_root = "" if base_url in (None, ".") else base_url
    if base_url is None:
        target_root = base_dir

    aliases: dict[str, list[str]] = {}
    for pattern, targets in sorted((raw_aliases.get("paths") or {}).items()):
        if not isinstance(pattern, str) or not isinstance(targets, list):
            continue
        resolved_targets: list[str] = []
        for target in targets:
            if not isinstance(target, str):
                continue
            if "*" in target:
                t_pre, t_suf = target.split("*", 1)
                dir_part = t_pre[:-1] if t_pre.endswith("/") else t_pre
                safe_dir = _safe_repo_path(target_root, dir_part or ".")
                if safe_dir is None:
                    limitations.append(f"Rejected path target escaping repository root for {pattern}.")
                    continue
                if not t_pre or t_pre.endswith("/"):
                    rebased = f"{safe_dir}/*{t_suf}" if safe_dir != "." else f"*{t_suf}"
                else:
                    rebased = f"{safe_dir}*{t_suf}" if safe_dir != "." else f"*{t_suf}"
                resolved_targets.append(rebased)
            else:
                safe_file = _safe_repo_path(target_root, target)
                if safe_file is None:
                    limitations.append(f"Rejected path target escaping repository root for {pattern}.")
                    continue
                resolved_targets.append(safe_file)
        if resolved_targets:
            aliases[pattern] = resolved_targets

    out: dict = {"base_url": base_url, "paths": aliases}
    if limitations:
        out["limitation"] = " ".join(dict.fromkeys(limitations))
    return out


def parse_tsconfig_aliases(tsconfig_path: str, raw_text: str) -> dict:
    """Parse committed tsconfig.json baseUrl and paths aliases read-only with strict bounds."""
    fact = tsconfig_source(raw_text)
    return rebase_tsconfig_aliases(
        tsconfig_path,
        fact.get("tsconfig_aliases") or {},
        existing_limitation=fact.get("limitation", ""),
    )


def find_nearest_tsconfig(file_path: str, tsconfigs_by_dir: dict[str, dict]) -> dict | None:
    """Walk all committed ancestor directories from a source file up to repo root '.'."""
    if not tsconfigs_by_dir:
        return None
    cur = PurePosixPath(file_path).parent
    while True:
        cur_str = str(cur)
        if cur_str in tsconfigs_by_dir:
            return tsconfigs_by_dir[cur_str]
        if cur_str == ".":
            return None
        cur = cur.parent


def resolve_ts_alias_targets(
    specifiers: list[str],
    tsconfig: dict,
    package_root: str,
    js_packages: dict[str, str],
) -> list[tuple[str, list[str]]]:
    """Resolve non-relative TS alias specifiers against parsed tsconfig paths/baseUrl.

    Exact pattern matches win first; otherwise only the single longest-prefix wildcard
    match (breaking ties by longest static suffix, then pattern) is selected. Fallback
    targets are tried only within that selected mapping—missing targets do not fall
    through to broader wildcard patterns or baseUrl. When an explicit ``paths`` rule
    matches a specifier but no local file exists in the owning package, ``(spec, [])``
    is returned so callers can record an unresolved alias. Unmatched external / scoped
    npm specifiers are omitted so they remain external.
    """
    pkg_files = {path for path, pkg in js_packages.items() if pkg == package_root}
    paths_map = tsconfig.get("paths") or {}
    base_url = tsconfig.get("base_url")
    results: list[tuple[str, list[str]]] = []

    wildcard_rules: list[tuple[int, int, str, str, str, list[str]]] = []
    for pattern, targets in paths_map.items():
        if "*" in pattern and pattern.count("*") == 1:
            pre, suf = pattern.split("*", 1)
            wildcard_rules.append((-len(pre), -len(suf), pattern, pre, suf, targets))
    wildcard_rules.sort()

    def _lookup(candidate: str) -> list[str]:
        if not candidate or candidate == ".":
            return []
        if package_root != "." and candidate != package_root and not candidate.startswith(package_root + "/"):
            return []
        suffix = PurePosixPath(candidate).suffix
        if suffix in JS_EXTENSION_SET:
            if candidate in pkg_files:
                return [candidate]
            stem = candidate[: -len(suffix)]
            return sorted(stem + alt for alt in _ESM_TS_FALLBACK.get(suffix, ()) if (stem + alt) in pkg_files)
        direct = sorted(f"{candidate}{ext}" for ext in JS_EXTENSIONS if f"{candidate}{ext}" in pkg_files)
        if direct:
            return direct
        return sorted(f"{candidate}/index{ext}" for ext in JS_EXTENSIONS if f"{candidate}/index{ext}" in pkg_files)

    for spec in specifiers:
        if not isinstance(spec, str) or _is_relative_specifier(spec) or "://" in spec:
            continue
        candidates: list[str] = []
        matched_paths_rule = False
        if "*" not in spec and spec in paths_map:
            matched_paths_rule = True
            candidates.extend(paths_map[spec])
        else:
            for _neg_pre, _neg_suf, _pattern, pre, suf, targets in wildcard_rules:
                if spec.startswith(pre) and spec.endswith(suf) and len(spec) >= len(pre) + len(suf):
                    matched_paths_rule = True
                    rest = spec[len(pre) : len(spec) - len(suf) if suf else len(spec)]
                    for target in targets:
                        if "*" in target and target.count("*") == 1:
                            t_pre, t_suf = target.split("*", 1)
                            cand = _safe_repo_path("", t_pre + rest + t_suf)
                        else:
                            cand = _safe_repo_path("", target)
                        if cand:
                            candidates.append(cand)
                    break
        if not matched_paths_rule and base_url:
            base_prefix = "" if base_url == "." else base_url + "/"
            cand = _safe_repo_path("", base_prefix + spec)
            if cand:
                candidates.append(cand)

        matched: list[str] = []
        for cand in candidates:
            hits = _lookup(cand)
            if hits:
                matched = hits
                break
        if matched or matched_paths_rule:
            results.append((spec, matched))
    return results
