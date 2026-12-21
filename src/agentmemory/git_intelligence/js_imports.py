"""Bounded, zero-execution static relative import parser and resolver for JS/TS files."""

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


def js_source(text: str) -> dict:
    """Extract bounded static relative imports/exports/require() from JS/TS source."""
    if text.count("\n") > 15000 or len(text) > 192000:
        raise ValueError
    cleaned = _strip_comments_and_templates(text)
    raw_specs: set[str] = set()
    for pattern in (_FROM_RE, _SIDE_EFFECT_RE, _REQUIRE_RE):
        for match in pattern.finditer(cleaned):
            spec = match.group("spec")
            if _is_relative_specifier(spec):
                raw_specs.add(spec)

    valid_specs: list[str] = []
    rejected_relative = 0
    for spec in sorted(raw_specs):
        if _valid_relative_specifier(spec):
            valid_specs.append(spec)
        else:
            rejected_relative += 1

    base_overhead = len(json.dumps({"relative_imports": []})) + _FACT_METADATA_RESERVE
    remaining = MAX_FACT_BYTES - base_overhead
    kept: list[str] = []
    truncated_relative = 0
    for index, spec in enumerate(valid_specs):
        if len(kept) == MAX_JS_RELATIVE_IMPORTS:
            truncated_relative += len(valid_specs) - index
            break
        cost = len(json.dumps(spec)) + 2
        if cost > remaining:
            truncated_relative += 1
            continue
        remaining -= cost
        kept.append(spec)

    facts: dict = {}
    if kept:
        facts["relative_imports"] = kept
    if truncated_relative:
        facts["truncated_relative_imports"] = truncated_relative
    if rejected_relative:
        facts["rejected_relative_imports"] = rejected_relative
    if truncated_relative and rejected_relative:
        facts["limitation"] = (
            f"Incomplete JS/TS imports: omitted {truncated_relative} relative (limit) and "
            f"{rejected_relative} relative (unsupported or rejected) JS/TS imports."
        )
    elif truncated_relative:
        facts["limitation"] = f"Import limit reached: omitted {truncated_relative} relative JS/TS imports."
    elif rejected_relative:
        facts["limitation"] = (
            f"Unsupported or rejected JS/TS imports: omitted {rejected_relative} relative JS/TS imports."
        )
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


def parse_tsconfig_aliases(tsconfig_path: str, raw_text: str) -> dict:
    """Parse committed tsconfig.json baseUrl and paths aliases read-only with strict bounds."""
    if len(raw_text.encode("utf-8")) > MAX_FACT_BYTES:
        return {"base_url": None, "paths": {}, "limitation": "tsconfig.json exceeds size limit."}
    cleaned = _strip_jsonc_trailing_commas(_strip_comments_and_templates(raw_text))
    try:
        doc = json.loads(cleaned)
    except json.JSONDecodeError:
        return {"base_url": None, "paths": {}, "limitation": "Malformed tsconfig.json."}
    if not isinstance(doc, dict):
        return {"base_url": None, "paths": {}, "limitation": "tsconfig.json must be a JSON object."}

    limitations: list[str] = []
    if "extends" in doc:
        limitations.append("tsconfig.json extends chains are not followed statically.")

    opts = doc.get("compilerOptions")
    if opts is None:
        opts = {}
    if not isinstance(opts, dict):
        return {"base_url": None, "paths": {}, "limitation": "Invalid compilerOptions in tsconfig.json."}

    tsconfig_dir = str(PurePosixPath(tsconfig_path).parent)
    base_dir = "" if tsconfig_dir == "." else tsconfig_dir

    base_url: str | None = None
    raw_base = opts.get("baseUrl")
    if isinstance(raw_base, str):
        safe_base = _safe_repo_path(base_dir, raw_base)
        if safe_base is None:
            limitations.append("Rejected baseUrl escaping repository root or using an absolute path.")
        else:
            base_url = safe_base

    raw_paths = opts.get("paths")
    aliases: dict[str, list[str]] = {}
    if isinstance(raw_paths, dict):
        target_root = "" if (base_url in (None, ".")) else base_url
        if base_url is None:
            target_root = base_dir
        for pattern, targets in sorted(raw_paths.items()):
            if len(aliases) >= MAX_TSCONFIG_ALIASES:
                limitations.append(f"Alias cap reached ({MAX_TSCONFIG_ALIASES}); remaining paths omitted.")
                break
            if not isinstance(pattern, str) or not pattern or not isinstance(targets, list):
                continue
            resolved_targets: list[str] = []
            for target in targets:
                if not isinstance(target, str):
                    continue
                if target.endswith("/*"):
                    safe_dir = _safe_repo_path(target_root, target[:-2])
                    if safe_dir is None:
                        limitations.append(f"Rejected path target escaping repository root for {pattern}.")
                        continue
                    resolved_targets.append(f"{safe_dir}/*" if safe_dir != "." else "*")
                else:
                    safe_file = _safe_repo_path(target_root, target)
                    if safe_file is None:
                        limitations.append(f"Rejected path target escaping repository root for {pattern}.")
                        continue
                    resolved_targets.append(safe_file)
            if resolved_targets:
                aliases[pattern] = resolved_targets

    result: dict = {"base_url": base_url, "paths": aliases}
    if limitations:
        result["limitation"] = " ".join(limitations)
    return result


def resolve_ts_alias_targets(
    specifiers: list[str],
    tsconfig: dict,
    package_root: str,
    js_packages: dict[str, str],
) -> list[tuple[str, list[str]]]:
    """Resolve non-relative TS alias specifiers against parsed tsconfig paths/baseUrl."""
    pkg_files = {path for path, pkg in js_packages.items() if pkg == package_root}
    paths_map = tsconfig.get("paths") or {}
    base_url = tsconfig.get("base_url")
    results: list[tuple[str, list[str]]] = []

    def _lookup(candidate: str) -> list[str]:
        if not candidate or candidate == ".":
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
        if spec in paths_map:
            candidates.extend(paths_map[spec])
        for pattern, targets in paths_map.items():
            if pattern.endswith("/*"):
                prefix = pattern[:-1]
                if spec.startswith(prefix):
                    rest = spec[len(prefix) :]
                    for target in targets:
                        if target.endswith("/*"):
                            t_prefix = target[:-1]
                            cand = _safe_repo_path("", t_prefix + rest)
                        elif target == "*":
                            cand = _safe_repo_path("", rest)
                        else:
                            cand = _safe_repo_path("", target)
                        if cand:
                            candidates.append(cand)
        if not candidates and base_url:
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
        if matched:
            results.append((spec, matched))
    return results
