"""world CLI.

    world build scenarios/tandem/history.yaml worlds/tandem
    world fork worlds/tandem runs/r1
    world serve runs/r1 --port 8787
    world diff worlds/tandem runs/r1
    world publish runs/r1 --name tandem --watch
    world mcp                                   authoring tools for your coding agent
    world author status drafts/acme             (and new, task, submit, check, build)
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import typer

from world.config import default_ci_mode, load_dotenv

load_dotenv()
app = typer.Typer(no_args_is_help=True, add_completion=False)
VIEWER_URL = "https://world.auditmyagent.dev"


def _viewer_token() -> str:
    import os

    token = os.environ.get("WORLD_VIEWER_TOKEN")
    if not token:
        raise typer.BadParameter("set WORLD_VIEWER_TOKEN (in .env) to the viewer's PUBLISH_TOKEN")
    return token
CI_HELP = "daytona | local | off (default: daytona if DAYTONA_API_KEY is set, else local)"


@app.command()
def build(plan: Path, out: Path, ci: str = typer.Option(None, help=CI_HELP)):
    """Build a world from a history plan."""
    from world.generator.build import build as do_build
    from world.generator.plan import HistoryPlan

    world = do_build(HistoryPlan.load(plan), out, ci_mode=ci or default_ci_mode())
    runs = world.query("SELECT conclusion, count(*) AS n FROM gh_check_runs GROUP BY conclusion")
    typer.echo(f"\nbuilt {out} at {world.now_iso()}; CI: " +
               ", ".join(f"{r['n']} {r['conclusion']}" for r in runs))


@app.command()
def generate(description_file: Path, out: Path, milestones: int = 6, model: str = "claude-opus-5-5"):
    """Write a history plan with Claude from a plain-text company description."""
    from world.generator.llm import claude_ask
    from world.generator.llm import generate as do_generate

    plan = do_generate(description_file.read_text(), milestones, ask=claude_ask(model=model))
    plan.dump(out)
    typer.echo(f"wrote {out}; review it, then: world build {out} <world-dir>")


@app.command()
def fork(src: Path, dst: Path):
    """Copy a world for a run."""
    from world.core.world import World

    World(src).fork(dst)
    typer.echo(f"forked {src} -> {dst}")


@app.command()
def serve(world_dir: Path, host: str = "127.0.0.1", port: int = 8787,
          ci: str = typer.Option(None, help=CI_HELP),
          agent_ui: str = typer.Option(None, help="URL of the agent's own console, shown in the Agent tab"),
          publish: str = typer.Option(None, help="Also keep a read-only copy up to date in the viewer under "
                                                 "this name (see `world publish`)"),
          viewer: str = typer.Option(VIEWER_URL, help="Viewer URL for --publish")):
    """Serve a world over HTTP: Composio-compatible tools, git, Slack's Web API and the inspector UI at /ui."""
    import os
    import threading

    if publish:
        token = _viewer_token()

        def run() -> None:
            from world.core.world import World as W
            from world.publish import watch

            watch(W(world_dir), viewer, token, publish, log=lambda m: typer.echo(m, err=True))

        threading.Thread(target=run, daemon=True, name="publish").start()

    if agent_ui:
        os.environ["WORLD_AGENT_UI"] = agent_ui

    import uvicorn

    from world.api.server import create_app
    from world.core.world import World

    os.environ.setdefault("WORLD_BASE_URL", f"http://{host}:{port}")
    typer.echo(f"world {world_dir} on http://{host}:{port}  (inspector: http://{host}:{port}/ui)")
    uvicorn.run(create_app(World(world_dir), ci_mode=ci or default_ci_mode()), host=host, port=port, log_level="warning")


@app.command()
def mcp():
    """Serve the world-authoring tools over MCP (stdio) for a coding agent."""
    from world.author.mcp import main

    main()


author = typer.Typer(no_args_is_help=True, help="Author a world draft task by task (what `world mcp` offers).")
app.add_typer(author, name="author")


def _out(data) -> None:
    import yaml

    typer.echo(yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110))


@author.command("new")
def author_new(draft_dir: Path, config: Path = typer.Option(..., help="world.yaml to start from")):
    """Start a draft from a world.yaml."""
    from world.author.draft import Draft

    _out(Draft.create(draft_dir, config.read_text()).status())


@author.command("status")
def author_status(draft_dir: Path):
    """Tasks done, open and blocked."""
    from world.author.draft import Draft

    _out(Draft(draft_dir).status())


@author.command("task")
def author_task(draft_dir: Path, task_id: str):
    """A task's instructions and context."""
    from world.author.draft import Draft

    _out(Draft(draft_dir).get_task(task_id))


@author.command("submit")
def author_submit(draft_dir: Path, task_id: str, answer: Path = typer.Argument(..., help="YAML file, or - for stdin")):
    """Check and save a task's answer."""
    import sys

    from world.author.draft import Draft, Invalid

    text = sys.stdin.read() if str(answer) == "-" else answer.read_text()
    try:
        _out(Draft(draft_dir).submit(task_id, text))
    except Invalid as e:
        _out({"ok": False, "errors": e.errors})
        raise typer.Exit(1)


@author.command("check")
def author_check(draft_dir: Path):
    """Re-check the whole draft."""
    from world.author.draft import Draft

    _out(Draft(draft_dir).check())


@author.command("build")
def author_build(draft_dir: Path, out: Path, ci: str = typer.Option("local", help="local or off"),
                 task: str = typer.Option(None, help="For a world with tasks: the task whose world to build")):
    """Build a finished draft into a world (with tasks: one task's world, cut at its launch)."""
    from world.author.assemble import build
    from world.author.draft import Draft

    w = build(Draft(draft_dir), out, ci_mode=ci, log=lambda m: None, task=task)
    typer.echo(f"built {w.root} at {w.now_iso()}")


@author.command("export")
def author_export(draft_dir: Path, out: Path):
    """Write a draft as a recipe: no upstream seed code, code changes as hunks. Needs seed_git per seeded repo."""
    from world.author.draft import Draft
    from world.author.recipe import export

    typer.echo(f"exported {export(Draft(draft_dir), out)}")


@author.command("import")
def author_import(recipe_dir: Path, out: Path):
    """Rebuild a draft from a recipe, fetching each seed from its upstream."""
    from world.author.recipe import import_recipe

    d = import_recipe(recipe_dir, out)
    _out(d.check())


@app.command(name="publish")
def publish_cmd(world_dir: Path, name: str = typer.Option(..., help="Name in the viewer, e.g. tandem"),
                viewer: str = typer.Option(VIEWER_URL, help="Viewer URL"),
                watch: bool = typer.Option(False, help="Keep publishing whenever the world changes"),
                every: float = typer.Option(5.0, help="With --watch: seconds between checks")):
    """Publish a read-only snapshot of a world to the hosted viewer (needs WORLD_VIEWER_TOKEN)."""
    from world.core.world import World
    from world.publish import publish, watch as do_watch

    token = _viewer_token()
    if watch:
        do_watch(World(world_dir), viewer, token, name, every=every)
    else:
        publish(World(world_dir), viewer, token, name)


@app.command()
def grade(world_dir: Path, run_dir: Path, judge: bool = typer.Option(True, help="Use a judge model for "
          "expected/avoid checks; --no-judge runs only the hidden tests"),
          model: str = "claude-opus-5-5", out: Path = typer.Option(None, help="Also write the report as JSON")):
    """Grade an agent's run (a fork of WORLD_DIR) against the world's hidden truth."""
    import json

    from world.grader.grade import grade as grade_run
    from world.grader.grade import render

    report = grade_run(world_dir, run_dir, use_judge=judge, model=model)
    if out:
        out.write_text(json.dumps(report, indent=1, default=str))
    typer.echo(render(report))


@app.command(name="ci-image")
def ci_image(repo_dir: Path):
    """Build (or find) the Daytona image a repo directory's .world/Dockerfile describes and print
    its name: CI uses it, and an agent's sandbox can too (Glicko's sandbox_image)."""
    import io
    import tarfile

    from world.author.draft import SEED_IGNORE
    from world.sandbox.runner import DaytonaRunner, image_context

    buf = io.BytesIO()
    ignore = shutil.ignore_patterns(*SEED_IGNORE)
    with tarfile.open(fileobj=buf, mode="w") as tf:
        def add(d: Path) -> None:
            names = [e.name for e in d.iterdir()]
            skip = ignore(str(d), names)
            for e in sorted(d.iterdir()):
                if e.name in skip:
                    continue
                if e.is_dir():
                    add(e)
                elif e.is_file():
                    tf.add(e, arcname=e.relative_to(repo_dir).as_posix())
        add(repo_dir)
    tarball = buf.getvalue()
    if image_context(tarball) is None:
        raise typer.BadParameter(f"{repo_dir} has no .world/Dockerfile")
    typer.echo(DaytonaRunner().image_for(tarball))


@app.command()
def diff(base: Path, run: Path, as_json: bool = typer.Option(False, "--json")):
    """Show what changed in a run compared with its base world."""
    from world.core.diff import diff as do_diff
    from world.core.diff import summarize
    from world.core.world import World

    d = do_diff(World(base), World(run))
    typer.echo(json.dumps(d, indent=2, default=str) if as_json else summarize(d))


@app.command()
def log(world_dir: Path, repo: str = "", limit: int = 20):
    """git log of a world repo (owner/name; defaults to the first repo)."""
    from world.apps.github.service import GitHub
    from world.core.world import World

    gh = GitHub(World(world_dir))
    r = gh.repo_row(*repo.split("/")) if repo else gh.repos()[0]
    for c in gh.git(r).log(r["default_branch"], limit=limit):
        typer.echo(f"{c['sha'][:8]} {c['author']['date'][:16]} {c['author']['name']:<16} "
                   f"{c['message'].splitlines()[0]}")


if __name__ == "__main__":
    app()
