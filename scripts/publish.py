"""Prüfung und atomare Veröffentlichung auf data. Ausschließlich aus dem Freigabejob."""
import argparse
import json
import os
import re
import subprocess
import tarfile
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from . import pack, prices
from .common import parse_stamp
from .tariffs import BERLIN

REF = "refs/heads/data"
MAIN = "refs/heads/main"


def git(repo, *args, worktree=None):
    cmd = ["git", "-C", str(repo)]
    if worktree:
        cmd.append("--work-tree=" + str(Path(worktree).resolve()))
    return subprocess.run(cmd + list(args), check=True, text=True, stdout=subprocess.PIPE).stdout.strip()


def previous(repo):
    git(repo, "fetch", "--no-tags", "--depth=3", "origin", REF)
    return git(repo, "rev-parse", "FETCH_HEAD")


def unpack(repo, rev, directory):
    """Der Quellbaum wird getrennt von der Arbeitskopie materialisiert."""
    directory = Path(directory)
    directory.mkdir()
    with TemporaryDirectory() as tmp:
        archive = Path(tmp) / "snapshot.tar"
        git(repo, "archive", "--format=tar", "--output=" + str(archive), rev)
        with tarfile.open(archive, "r") as stream:
            stream.extractall(directory, filter="data")


def plan(stats, now, scheduled):
    if not scheduled:
        return "build"
    stamp = parse_stamp(stats["built"])
    if stamp.astimezone(BERLIN).date() != now.astimezone(BERLIN).date():
        return "build"
    if not stats.get("sources"):
        return "build"
    # Ein ausgefallener OSM-Abruf benötigt beim nächsten Lauf wieder das Werkzeug osmium.
    if "osm" in stats.get("retry", []):
        return "build"
    if stats.get("retry"):
        return "retry"
    return "skip"


def prepare(repo, directory, scheduled):
    head = previous(repo)
    unpack(repo, head, directory)
    stats = json.loads((directory / "stats.json").read_bytes())
    if (directory / "manifest.json").is_file():
        pack.validate(directory)
    elif stats.get("sources"):
        raise ValueError("Manifest des letzten Datenstands fehlt")
    action = plan(stats, datetime.now(timezone.utc), scheduled)
    return {"previous": head, "action": action}


def _history(repo, current):
    """Zwei Vorgängerbäume erhalten. Keine unbeschränkt wachsende Historie mit täglichen Komplettdaten."""
    ancestors = git(repo, "rev-list", "--max-count=2", current).splitlines()
    parent = []
    for rev in reversed(ancestors):
        tree = git(repo, "rev-parse", rev + "^{tree}")
        retained = git(repo, "commit-tree", tree, *parent, "-m", "Datenstand " + rev)
        parent = ["-p", retained]
    return parent


def _price_commit(repo, directory, stats, main):
    """Ein zusätzlicher Commit darf ausschließlich die geprüfte Tarifdatei enthalten."""
    content = prices.rebuild(repo / "tarife.json", directory, stats)
    with TemporaryDirectory() as work:
        (Path(work) / "tarife.json").write_bytes(content)
        git(repo, "read-tree", main, worktree=work)
        git(repo, "add", "--", "tarife.json", worktree=work)
        tree = git(repo, "write-tree", worktree=work)
    if git(repo, "diff", "--name-only", main, tree) != "tarife.json":
        raise ValueError("Unerwartete Änderung auf main")
    return git(repo, "commit-tree", tree, "-p", main, "-m", "Betreibertarife automatisch abgeglichen")


def publish(repo, directory, expected, *, main=None, rollback=False):
    """Der Lease verhindert, dass ein überholter Lauf einen neueren Stand überschreibt."""
    if not re.fullmatch(r"[a-f0-9]{40}", expected):
        raise ValueError("Ungültige Basisrevision")
    head = previous(repo)
    if head != expected:
        raise ValueError("data wurde während des Builds geändert")
    if main and git(repo, "ls-remote", "origin", MAIN).split()[0] != main:
        raise ValueError("main wurde während des Builds geändert")
    if rollback:
        prior = git(repo, "rev-parse", head + "^")
        unpack(repo, prior, directory)
    generation = pack.validate(directory)
    stats = json.loads((directory / "stats.json").read_bytes())
    if stats.get("offline") or not stats.get("sources", {}).get("osm"):
        raise ValueError("Lokaler oder unvollständiger Build")
    git(repo, "config", "user.name", "github-actions[bot]")
    git(repo, "config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    updated = None
    if main and rollback and stats.get("build_info", {}).get("tarife_sha256") != pack.digest(
            (repo / "tarife.json").read_bytes()):
        raise ValueError("Rollback mit abweichenden Widget-Tarifen gesperrt")
    if (stats.get("tarif_updates") or stats.get("tarif_sperren")) and not rollback:
        if not main or git(repo, "rev-parse", "HEAD") != main:
            raise ValueError("Fehlende oder geänderte Tarifbasis")
        updated = _price_commit(repo, directory, stats, main)
    git(repo, "read-tree", "--empty", worktree=directory)
    git(repo, "add", "-f", "-A", "--", ".", worktree=directory)
    tree = git(repo, "write-tree", worktree=directory)
    parents = _history(repo, head)
    message = ("Rollback" if rollback else "Parkplatz-Kacheln") + " " + stats["built"] + " " + generation[:12]
    commit = git(repo, "commit-tree", tree, *parents, "-m", message)
    refs = [commit + ":" + REF]
    if updated:
        refs.append(updated + ":" + MAIN)
    git(repo, "push", "--atomic", "--force-with-lease=" + REF + ":" + expected, "origin", *refs)
    if git(repo, "ls-remote", "origin", REF).split()[0] != commit:
        raise ValueError("Veröffentlichung konnte nicht bestätigt werden")
    if updated:
        if git(repo, "ls-remote", "origin", MAIN).split()[0] != updated:
            raise ValueError("Tarifaktualisierung konnte nicht bestätigt werden")
        print(f"main {updated} mit {len(stats['tarif_updates'])} Preisänderungen und "
              f"{len(stats['tarif_sperren'])} gesperrten Radien")
    return commit


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("prepare", "publish", "rollback"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--scheduled", action="store_true")
    parser.add_argument("--expected")
    args = parser.parse_args()
    repo = Path.cwd()
    if args.command == "prepare":
        values = prepare(repo, args.directory, args.scheduled)
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            for k, v in values.items():
                print(f"{k}={v}", file=out)
        print(values)
    else:
        if os.environ.get("GITHUB_REF") != "refs/heads/main":
            raise ValueError("Freigabe nur von main")
        commit = publish(repo, args.directory, args.expected, main=os.environ["GITHUB_SHA"],
                         rollback=args.command == "rollback")
        print(f"data {commit}")


if __name__ == "__main__":
    main()
