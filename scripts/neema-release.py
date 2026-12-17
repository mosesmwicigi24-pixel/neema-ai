#!/usr/bin/env python3
"""Sign approved web releases in CI and apply them from the VPS timer."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import urllib.request


REPO = Path("/home/neema/neema-ai")
STATE = Path("/var/lib/neema-release")
PUBLIC_KEY = Path("/etc/neema-release/public.pem")
RELEASE_REF = "refs/heads/neema-live"
IMAGE_PREFIX = "ghcr.io/mosesmwicigi24-pixel/neema-ai-"
COMPOSE_FILES = ("docker-compose.yml", "docker-compose.vps.yml")


def run(*args, capture=False):
    return subprocess.run(args, check=True, capture_output=capture)


def read_release(path):
    release = json.loads(path.read_bytes())
    if not isinstance(release, dict) or set(release) != {"sequence", "commit", "api", "web"}:
        raise ValueError("Release record must contain sequence, commit, api and web")
    if type(release["sequence"]) is not int or release["sequence"] < 1:
        raise ValueError("Invalid release sequence")
    for field, pattern in (("commit", r"[0-9a-f]{40}"),
                           ("api", r"sha256:[0-9a-f]{64}"),
                           ("web", r"sha256:[0-9a-f]{64}")):
        if not isinstance(release[field], str) or not re.fullmatch(pattern, release[field]):
            raise ValueError(f"Invalid {field} in release record")
    return release


def write_release(path, signature, key, sequence, commit, api, web):
    release = dict(sequence=sequence, commit=commit, api=api, web=web)
    path.write_text(json.dumps(release, indent=2) + "\n")
    read_release(path)
    run("openssl", "pkeyutl", "-sign", "-rawin", "-inkey", key,
        "-in", path, "-out", signature)


def verify_release(path, signature, public_key):
    run("openssl", "pkeyutl", "-verify", "-rawin", "-pubin", "-inkey", public_key,
        "-in", path, "-sigfile", signature, capture=True)
    return read_release(path)


def next_release(candidate, active, attempted):
    if candidate == active:
        return False
    if candidate["sequence"] <= active["sequence"]:
        raise ValueError("Release sequence must advance beyond the active release")
    if attempted and candidate["sequence"] <= attempted["sequence"]:
        raise ValueError("Release was already attempted. Review service status before approving a new release.")
    return True


def save_state(destination, payload):
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as saved:
        saved.write(payload)
    os.replace(saved.name, destination)


def git(*args, capture=False):
    return run("sudo", "-u", "neema", "git", "-C", REPO, *args, capture=capture)


def wait_for_health(commit):
    for _ in range(20):
        try:
            with urllib.request.urlopen("http://127.0.0.1:8000/api/health", timeout=4) as api:
                status = json.load(api)
            if status["status"] == "ok" and status["version"] == commit:
                with urllib.request.urlopen("http://127.0.0.1:3000/login", timeout=4) as web:
                    if web.status == 200:
                        return
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(6)
    raise RuntimeError(f"API and web did not pass the health check for {commit}")


def apply():
    active_path = STATE / "active.json"
    attempted_path = STATE / "attempted.json"
    active = read_release(active_path)
    attempted = read_release(attempted_path) if attempted_path.exists() else None

    # Fetch only the signed release record. The VPS checkout does not follow main.
    git("fetch", "--quiet", "--no-tags", "origin", RELEASE_REF)
    with tempfile.TemporaryDirectory(prefix="neema-release-", dir=STATE) as tmp:
        directory = Path(tmp)
        record, signature = directory / "release.json", directory / "release.sig"
        record.write_bytes(git("show", "FETCH_HEAD:release.json", capture=True).stdout)
        signature.write_bytes(git("show", "FETCH_HEAD:release.sig", capture=True).stdout)
        release = verify_release(record, signature, PUBLIC_KEY)
        if not next_release(release, active, attempted):
            print(f"Approved release {active['commit']} is already active")
            return

        commit = release["commit"]
        git("fetch", "--quiet", "--no-tags", "origin", commit)
        compose_dir = STATE / "configs" / f"{release['sequence']}-{commit}"
        compose_dir.mkdir(parents=True, exist_ok=True)
        for name in COMPOSE_FILES:
            (compose_dir / name).write_bytes(git("show", f"{commit}:{name}", capture=True).stdout)
        pinned = compose_dir / "images.json"
        pinned.write_text(json.dumps({"services": {
            service: {"image": f"{IMAGE_PREFIX}{service}@{release[service]}"}
            for service in ("api", "web")
        }}))
        compose = ["docker", "compose", "--project-directory", REPO,
                   "--env-file", REPO / ".env", "-p", "neema-ai"]
        for path in (*COMPOSE_FILES, pinned.name):
            compose += ["-f", compose_dir / path]

        # A registry outage leaves both containers running. Once a release begins
        # starting containers (and possibly running migrations), don't retry it
        # automatically after a failure.
        run(*compose, "pull", "--quiet", "api", "web")
        save_state(attempted_path, record.read_bytes())
        run(*compose, "up", "-d", "--no-deps", "--no-build", "--pull", "never", "api", "web")
        wait_for_health(commit)
        save_state(active_path, record.read_bytes())
        print(f"Approved release {commit} is healthy")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("apply")
    writer = commands.add_parser("write")
    verifier = commands.add_parser("verify")
    for command in (writer, verifier):
        command.add_argument("--record", type=Path, required=True)
        command.add_argument("--signature", type=Path, required=True)
        command.add_argument("--key", type=Path, required=True)
    writer.add_argument("--sequence", type=int, required=True)
    for field in ("commit", "api", "web"):
        writer.add_argument(f"--{field}", required=True)
    args = parser.parse_args()
    if args.command == "apply":
        apply()
    elif args.command == "verify":
        print(json.dumps(verify_release(args.record, args.signature, args.key)))
    else:
        write_release(args.record, args.signature, args.key, args.sequence,
                      args.commit, args.api, args.web)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"Neema release failed: {error}") from error
