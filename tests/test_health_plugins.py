import json
import random
import sqlite3
from contextlib import closing
from http.client import HTTPConnection
from itertools import combinations
from pathlib import Path
from threading import Thread

import pytest
from typer.testing import CliRunner

from agentmemory import preferences
from agentmemory.cli import app
from agentmemory.dashboard import backups, schedule
from agentmemory.dashboard.data import Dashboard
from agentmemory.dashboard.server import LocalServer
from agentmemory.evidence import DecisionEvidence
from agentmemory.health.analyzer import analyze
from agentmemory.health.similarity import similar_pairs
from agentmemory.plugins import registry
from agentmemory.plugins.health_rules import matches
from agentmemory.plugins.loader import parse
from agentmemory.preferences import scope_key
from agentmemory.storage import add_decision, initialize_storage

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "plugins"


@pytest.fixture
def memory(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "registry_path", lambda: tmp_path / "plugins.db")
    monkeypatch.setattr(preferences, "settings_path", lambda: tmp_path / "preferences.db")
    monkeypatch.setattr(backups, "default_database_path", lambda: tmp_path / "local.db")
    return Dashboard(tmp_path, "sample", tmp_path / "memory.db")


def checks(memory):
    return {item["code"]: item for item in analyze(memory)["checks"]}


def test_health_json_is_scoped_and_read_only(memory):
    assert analyze(memory)["status"] == "unknown"
    assert not memory.database.exists()
    with closing(sqlite3.connect(memory.database)) as db, db:
        initialize_storage(db)
        for value in ("red", "green"):
            add_decision(db, project_id="sample", title="Sensitive title", body="color policy " + value,
                         decision_key="theme", decision_value=value)
        add_decision(db, project_id="other", title="Sensitive title", body="color policy white")
        add_decision(db, project_id="sample", title="Old", body="Private body")
        add_decision(db, project_id="sample", title="File", body="Check source",
                     evidence=DecisionEvidence("a" * 40, ()))
        db.execute("UPDATE decision_activity SET touched_at=0")
    before = memory.database.read_bytes()
    data = checks(memory)
    assert data["conflicts"]["count"] == 2
    assert data["similarity"]["count"] == 1
    assert data["archive"]["examples"] == [["4"]]
    assert data["evidence"]["examples"] == [["5"]]
    args = ["health", "--json", "--db", str(memory.database), "--project", "sample"]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0 and json.loads(result.output) == analyze(memory)
    assert "Sensitive" not in result.output and "Private" not in result.output
    assert str(memory.directory) not in result.output
    assert before == memory.database.read_bytes()


def test_backup_states_legacy_and_corruption(memory, monkeypatch):
    with closing(sqlite3.connect(memory.database)) as db, db:
        db.execute("CREATE TABLE decisions(id INTEGER PRIMARY KEY, project_id TEXT, title TEXT, body TEXT)")
        db.execute("INSERT INTO decisions VALUES (1, 'sample', 'Old', 'Legacy')")
    assert analyze(memory)["status"] == "healthy"
    assert checks(memory)["backups"]["severity"] == "info"
    schedule.configure(memory, 24)
    assert checks(memory)["backups"]["severity"] == "warning"
    monkeypatch.setattr(backups, "copy_project", lambda *args: pytest.fail("Unexpected write"))
    with closing(sqlite3.connect(schedule._path(memory))) as db, db:
        db.execute("UPDATE policy SET state='failed'")
    assert analyze(memory)["status"] == "critical"
    memory.database.write_bytes(b"damaged")
    assert checks(memory)["database"]["severity"] == "critical"


def test_index_matches_exhaustive_pairs():
    rng = random.Random(41)
    words = [set(rng.sample(range(16), rng.randint(1, 13))) for _ in range(120)]
    items = [dict(id=str(i), title="", body=" ".join(map(str, w))) for i, w in enumerate(words)]
    count, examples, candidates, complete = similar_pairs(items)
    expected = sum(len(a & b) >= 2 and 2 * len(a & b) / (len(a) + len(b)) >= .7
                   for a, b in combinations(words, 2))
    assert complete and count == expected and candidates < 7140
    assert len({tuple(pair) for pair in examples}) == len(examples)


def test_multilingual_benchmark_fixture_reports_expected_pairs():
    import importlib.util

    script = Path(__file__).resolve().parents[1] / "benchmarks" / "health.py"
    spec = importlib.util.spec_from_file_location("agentmemory_bench_health", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    result = module.measure_multilingual()
    assert result["fixture"] == "multilingual"
    assert result["complete"] is True
    assert result["records"] == len(module.MULTILINGUAL_RECORDS)
    assert result["expected"] == len(module.EXPECTED_MULTILINGUAL_PAIRS)
    assert result["matched"] == result["expected"]
    assert result["missed"] == []
    assert result["unexpected"] == []


@pytest.mark.parametrize("raw", [
    b"invalid", b"x" * 16385, b"\xff", b'version=true', b'version=1\ntemplate="$command"',
    b'version=1\ntemplate="api_key=synthetic-test-value-42 $body"',
    b'version=2\ntype="export"\nname="../file"\ntemplate="$id"\ndescription="test"',
    b'version=2\nname="script"\ntype="python"\ndescription="test"\ncommand="test"',
])
def test_bad_plugins(raw):
    with pytest.raises(ValueError):
        parse(raw)


def test_rule_validation_and_matching():
    source = (EXAMPLES / "require-evidence.toml").read_bytes()
    for bad in [source.replace(b"false", b"1"), source.replace(b"warning", b"critical"),
                source.replace(b"equals", b"regex"), source + b'\nsql="SELECT 1"']:
        with pytest.raises(ValueError):
            parse(bad)
    item = dict(title="Title", body="Summary", key=None, commit=None)
    for field, value in [("title", "TITLE"), ("body", "summary"), ("has_key", False),
                         ("body_length", 6), ("age_days", 8), ("has_evidence", False)]:
        assert matches(dict(field=field, value=value), item, 9)
    assert not matches(dict(field="age_days", value=1), item, None)


def test_review_todos_example_matches_body_only():
    spec = parse((EXAMPLES / "review-todos.toml").read_bytes())
    assert spec["name"] == "review-todos"
    assert spec["type"] == "health-rule"
    rule = spec["rule"]
    assert rule["severity"] == "info"
    assert matches(rule, dict(
        title="Review cache invalidation",
        body="TODO: confirm the cache invalidation strategy.",
        key=None,
        commit=None,
    ), None)
    assert matches(rule, dict(
        title="Review cache invalidation",
        body="todo: confirm the cache invalidation strategy.",
        key=None,
        commit=None,
    ), None)
    assert not matches(rule, dict(
        title="TODO: review cache invalidation",
        body="The cache invalidation strategy has been confirmed.",
        key=None,
        commit=None,
    ), None)


def test_cli_template_lifecycle(memory):
    runner = CliRunner()
    opts = ["--project", memory.scope, "--db", str(memory.database)]
    memory.write("add", dict(title="Local", body="Reason"))
    path = str(EXAMPLES / "decision-summary.toml")
    assert runner.invoke(app, ["plugin", "validate", path]).exit_code == 0
    assert runner.invoke(app, ["plugin", "install", path, *opts]).exit_code == 0
    assert runner.invoke(app, ["plugin", "install", path, *opts]).exit_code != 0
    assert "disabled" in runner.invoke(app, ["plugin", "list", *opts]).output
    target = memory.directory / "out.txt"
    export = ["export", "--installed", "decision-summary", "--output", str(target), *opts]
    assert runner.invoke(app, export).exit_code != 0 and not target.exists()
    for action in ("enable", "disable", "remove"):
        args = ["plugin", action, "decision-summary", *opts]
        if action == "remove":
            assert runner.invoke(app, args).exit_code != 0
            args.append("--yes")
        assert runner.invoke(app, args).exit_code == 0
        if action == "enable":
            assert runner.invoke(app, export).exit_code == 0
            assert "Reason" in target.read_text(encoding="utf-8")
    assert not registry.installed(scope_key(memory.database, memory.scope))


def test_dashboard_auth_rules_and_isolation(memory):
    memory.write("add", dict(title="Local", body="Reason"))
    with LocalServer(memory, 0) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        headers = {"Content-Type": "application/json", "Origin": "http://" + server.host}

        def request(fields=None, path="plugins"):
            with closing(HTTPConnection(server.host, timeout=5)) as client:
                body = json.dumps(fields) if fields else None
                client.request("POST" if body else "GET", "/api/" + path, body, headers)
                response = client.getresponse()
                return response.status, json.loads(response.read())

        try:
            assert request()[0] == request(path="health")[0] == 403
            headers["X-AgentMemory"] = server.token
            for name in ("require-evidence", "decision-summary"):
                text = (EXAMPLES / (name + ".toml")).read_text(encoding="utf-8")
                assert request(dict(action="install", toml=text))[0] == 200
                assert request(dict(action="enable", name=name))[0] == 200
            assert request(dict(action="remove", name="require-evidence"))[0] == 400
            assert request(dict(action="install", path="private.toml"))[0] == 400
            assert "Reason" in request(dict(action="export", name="decision-summary"))[1]["content"]
            assert request(path="health")[1] == analyze(memory)
            assert checks(memory)["rule:require-evidence"]["count"] == 1
            assert not registry.installed(scope_key(memory.database, "other"))
            with closing(sqlite3.connect(registry.registry_path())) as db, db:
                db.execute("UPDATE plugins SET data=? WHERE name='decision-summary'", (b"broken",))
            assert checks(memory)["rule:require-evidence"]["count"] == 1
            assert checks(memory)["plugins"]["severity"] == "warning"
            assert request(dict(action="remove", name="require-evidence", confirm=True))[0] == 200
        finally:
            server.shutdown()
            thread.join()
