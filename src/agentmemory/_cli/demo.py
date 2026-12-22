"""Launch a disposable example without changing the caller's working directory or profile."""

import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import typer


def demo(dashboard: bool = typer.Option(False, "--dashboard", help="Explore the demo until Ctrl+C."),
         open_browser: bool = typer.Option(True, "--open/--no-open", help="Open the demo in a browser.")):
    """See a staged Redis change checked against a real, temporary Git history."""
    try:
        with TemporaryDirectory(prefix="agentmemory-demo-") as directory:
            home = Path(directory).resolve()
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith(("AGENTMEMORY_", "GIT_", "XDG_"))}
            env.update(TEMP=str(home), TMP=str(home), TMPDIR=str(home),
                       HOME=str(home), USERPROFILE=str(home), LOCALAPPDATA=str(home),
                       APPDATA=str(home), XDG_DATA_HOME=str(home), XDG_CONFIG_HOME=str(home),
                       AGENTMEMORY_USAGE="0")
            command = [sys.executable, "-I", "-u", "-m", "agentmemory.demo"]
            if dashboard:
                command.append("--dashboard")
                if not open_browser:
                    command.append("--no-open")
            with subprocess.Popen(command, cwd=home, env=env) as child:
                try:
                    code = child.wait()
                except KeyboardInterrupt:
                    if child.poll() is None:
                        child.terminate()
                    return
            if code:
                raise typer.Exit(1)
    except OSError as error:
        typer.echo("Cannot start or clean up the temporary demo. Check temporary storage.", err=True)
        raise typer.Exit(1) from error
