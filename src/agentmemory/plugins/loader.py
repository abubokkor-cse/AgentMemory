"""Validate TOML before storing it and again before use."""

import re
import tomllib
from pathlib import Path
from string import Template

from ..secret_filter import reject_secrets

MAX_PLUGIN_BYTES = 16384
NAME = re.compile(r"[a-z][a-z0-9-]{0,63}")


def read_file(path: Path) -> bytes:
    if path.suffix.lower() != ".toml" or not path.is_file():
        raise ValueError("Choose a local TOML plugin file.")
    with path.open("rb") as stream:
        return stream.read(MAX_PLUGIN_BYTES + 1)


def _text(value, limit=256):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or not value.isprintable():
        raise ValueError("Expected non-empty printable plugin text.")
    reject_secrets(value)


def _check_rule(rule):
    if not isinstance(rule, dict) or set(rule) != {"field", "operator", "value", "severity", "message"}:
        raise ValueError("Provide field, operator, value, severity and message.")
    field, operator, value = rule["field"], rule["operator"], rule["value"]
    _text(rule["message"])
    if rule["severity"] not in ("info", "warning"):
        raise ValueError("Use info or warning severity.")
    if field in ("has_evidence", "has_key") and operator == "equals" and type(value) is bool:
        return
    if field in ("age_days", "body_length") and operator == "gt" and type(value) is int and value >= 0:
        return
    if field in ("title", "body") and operator == "contains":
        _text(value)
        return
    raise ValueError("Unsupported field, operator or value type.")


GUARDRAIL_OUTCOMES = frozenset({"info", "review_required", "violation"})
NPM_DEPENDENCY_GROUPS = frozenset({"dependencies", "devDependencies", "peerDependencies", "optionalDependencies"})
_OVERLY_BROAD_GLOBS = frozenset({"*", "**", "**/*", "./*", "./**"})
_GLOB_RE = re.compile(r"^[A-Za-z0-9._/*-]+$")
_DEP_NAME_RE = re.compile(r"^(?:@[a-z0-9._-]+/)?[a-z0-9][a-z0-9._-]{0,127}$")


def _check_glob(value, label):
    _text(value, 160)
    cleaned = value.strip()
    if (
        cleaned in _OVERLY_BROAD_GLOBS
        or cleaned.startswith("/")
        or ".." in cleaned.split("/")
        or "\\" in cleaned
        or not _GLOB_RE.fullmatch(cleaned)
        or not any(ch.isalnum() for ch in cleaned)
    ):
        raise ValueError(f"Provide a bounded repository-relative glob for {label}.")


def _check_guardrail(guardrail):
    if not isinstance(guardrail, dict):
        raise ValueError("Provide a [guardrail] table.")
    kind = guardrail.get("kind")
    if kind not in ("dependency", "boundary"):
        raise ValueError("Guardrail kind must be dependency or boundary.")
    outcome = guardrail.get("outcome")
    if not isinstance(outcome, str) or outcome not in GUARDRAIL_OUTCOMES:
        raise ValueError("Guardrail outcome must be info, review_required or violation.")
    _text(guardrail.get("message"))
    if "decision_id" in guardrail:
        did = guardrail["decision_id"]
        if type(did) is not int or not 0 < did < 2**63:
            raise ValueError("Guardrail decision_id must be a positive integer.")
    if kind == "dependency":
        allowed_keys = {"kind", "outcome", "message", "dependency", "ecosystem", "package", "decision_id", "groups"}
        if not set(guardrail) <= allowed_keys or "dependency" not in guardrail:
            raise ValueError("Dependency guardrail requires dependency, outcome and message.")
        dep = guardrail["dependency"]
        _text(dep, 128)
        if not _DEP_NAME_RE.fullmatch(dep.strip().lower()):
            raise ValueError("Provide a valid normalized dependency name.")
        eco = guardrail.get("ecosystem", "any")
        if eco not in ("any", "python", "javascript"):
            raise ValueError("Guardrail ecosystem must be any, python or javascript.")
        if "groups" in guardrail:
            groups = guardrail["groups"]
            if eco == "python":
                raise ValueError("Guardrail groups scoping is only supported for npm (javascript) dependencies.")
            if (
                not isinstance(groups, list)
                or not groups
                or any(not isinstance(g, str) or g not in NPM_DEPENDENCY_GROUPS for g in groups)
                or len(set(groups)) != len(groups)
            ):
                raise ValueError(
                    "Guardrail groups must be a non-empty list of unique npm dependency groups "
                    "(dependencies, devDependencies, peerDependencies, optionalDependencies)."
                )
        pkg = guardrail.get("package", "")
        if pkg != "":
            _check_glob(pkg, "package")
        return
    allowed_keys = {"kind", "outcome", "message", "source", "target", "scope", "decision_id"}
    if not set(guardrail) <= allowed_keys or "source" not in guardrail or "target" not in guardrail:
        raise ValueError("Boundary guardrail requires source, target, outcome and message.")
    _check_glob(guardrail["source"], "source")
    _check_glob(guardrail["target"], "target")
    scope = guardrail.get("scope", "module")
    if scope not in ("module", "package"):
        raise ValueError("Boundary guardrail scope must be module or package.")


def parse(data: bytes) -> dict:
    if len(data) > MAX_PLUGIN_BYTES:
        raise ValueError("Plugins must be at most 16 KiB.")
    try:
        spec = tomllib.loads(data.decode("utf-8"))
    except (RecursionError, ValueError):
        raise ValueError("Invalid UTF-8 TOML plugin.") from None
    if type(spec.get("version")) is not int:
        raise ValueError("Expected an integer plugin version.")
    if spec["version"] == 1 and set(spec) == {"version", "template"}:
        spec["type"] = "export"
    elif spec["version"] == 2:
        _text(spec.get("name"), 64)
        if not NAME.fullmatch(spec["name"]):
            raise ValueError("Use a lowercase plugin name with letters, digits and hyphens.")
        _text(spec.get("description"))
        kind = spec.get("type")
        if kind not in ("health-rule", "export", "guardrail"):
            raise ValueError("Expected health-rule, guardrail or export.")
        payload = {"health-rule": "rule", "guardrail": "guardrail", "export": "template"}[kind]
        if set(spec) != {"version", "type", "description", "name", payload}:
            raise ValueError("Unexpected or missing plugin fields.")
        if payload == "rule":
            _check_rule(spec["rule"])
            return spec
        if payload == "guardrail":
            _check_guardrail(spec["guardrail"])
            return spec
    else:
        raise ValueError("Unsupported plugin version or fields.")
    if not isinstance(spec["template"], str):
        raise ValueError("Expected a text template.")
    reject_secrets(spec["template"])
    template = Template(spec["template"])
    if spec["version"] == 2 and sum(1 for _ in template.pattern.finditer(template.template)) > 32:
        raise ValueError("Use at most 32 substitutions per record.")
    names = template.get_identifiers()
    if not template.is_valid() or not names or not set(names) <= {"id", "title", "body"}:
        raise ValueError("Use $id, $title or $body. Escape dollar signs with $$.")
    return spec


def template_renderer(spec):
    if spec["type"] != "export":
        raise ValueError("Select an export plugin.")
    return Template(spec["template"]).substitute
