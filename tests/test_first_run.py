import json
import subprocess

from typer.testing import CliRunner

from agentmemory.cli import app
from agentmemory.demo import prepare
from agentmemory._cli.status import summary


def test_demo_detects_redis_and_preserves_external_state(tmp_path, monkeypatch, capfd):
    monkeypatch.chdir(tmp_path)
    db = tmp_path / "original.sqlite3"
    db.write_bytes(b"unchanged")
    monkeypatch.setenv("AGENTMEMORY_DB", str(db))
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "foreign"))
    result = CliRunner().invoke(app, ["demo"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    stdout = capfd.readouterr().out
    assert "reintroduced dependency" in stdout
    assert "redis" in stdout.lower()
    assert db.read_bytes() == b"unchanged"
    assert list(tmp_path.iterdir()) == [db]


def test_status_scoped_and_read_only(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    db = tmp_path / "named.sqlite3"
    runner = CliRunner()
    opts = ["--project", "first", "--db", str(db)]
    def read():
        result = runner.invoke(app, ["status", "--json", *opts])
        assert result.exit_code == 0, result.output
        assert "private" not in result.output and str(tmp_path) not in result.output
        return json.loads(result.stdout)
    assert read()["decisions"] == 0
    assert not db.exists()
    for name in ("first", "second"):
        assert runner.invoke(app, ["add", "--project", name, "--db", str(db),
                                   "--title", "private", "--body", "private content"]).exit_code == 0
    assert runner.invoke(app, ["error-add", "--error", "private", "--solution", "private", *opts]).exit_code == 0
    before = db.read_bytes()
    report = read()
    assert report["decisions"] == report["errors"] == 1
    assert report["registrations"] == {} and report["scan"] == "named"
    assert db.read_bytes() == before


def test_demo_status_uses_real_git_scan(tmp_path):
    memory = prepare(tmp_path)
    assert memory.read()["demo"]
    data = summary(memory)
    assert data["scanned_commits"] == 3
    assert data["decisions"] == 1
    assert set(data["registrations"].values()) == {"missing"}
    assert "SQLite" not in json.dumps(data)


def test_unscanned_git_status_creates_nothing(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["status", "--db", "missing.db", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["scan"] == "empty"
    assert not (tmp_path / "missing.db").exists()


def test_status_does_not_report_a_broken_database_as_empty(tmp_path):
    db = tmp_path / "private.sqlite3"
    db.write_bytes(b"invalid database contents" * 10)
    result = CliRunner().invoke(app, ["status", "--project", "demo", "--db", str(db), "--json"])
    assert result.exit_code == 1
    assert "error" in json.loads(result.stdout)
    assert db.name not in result.output
