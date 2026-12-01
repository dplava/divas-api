"""
Clone or update the Digital Virginias partner repositories into DATA_DIR, then set each XML file's
modification time to the time of the last commit that changed it.

The OAI-PMH endpoint uses file modification times as record datestamps. A fresh clone would stamp every
file with the clone time, so without this step every restart or new container would report every record
as just modified, and separate containers would disagree with each other. Commit times are the same in
every clone.

Commits are followed along the first-parent history, so a file changed on a merged branch is dated by
when the merge landed, not by when the branch commit was authored.

Usage: python data_sync.py    (one pass; exits non-zero if any repository failed)
"""

import json, logging, os, shutil, subprocess, sys, time

import settings

log = logging.getLogger("data_sync")

GIT_TIMEOUT = 600  # seconds; a hung network operation must not stall the sync loop forever


def status_file():
    return os.path.join(settings.DATA_DIR, settings.SYNC_STATUS_NAME)


def git(*args, cwd=None):
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=GIT_TIMEOUT)
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def sync_repository(name):
    """Clone or hard-reset one repository to the remote's default branch. Returns the HEAD commit."""
    url = f"{settings.config['github_org_url'].rstrip('/')}/{name}.git"
    path = os.path.join(settings.DATA_DIR, name)

    if os.path.isdir(os.path.join(path, ".git")):
        git("remote", "set-url", "origin", url, cwd=path)
        git("fetch", "--quiet", "--prune", "origin", cwd=path)
        #follow the remote's default branch even if it is renamed, and discard anything a force-push removed
        git("remote", "set-head", "origin", "--auto", cwd=path)
        git("reset", "--quiet", "--hard", "origin/HEAD", cwd=path)
        git("clean", "--quiet", "-fdx", cwd=path)
    else:
        #clone into a hidden directory (ignored by the endpoint) and rename into place, so a half-finished
        #clone is never served
        tmp = os.path.join(settings.DATA_DIR, f".{name}.cloning")
        shutil.rmtree(tmp, ignore_errors=True)
        git("clone", "--quiet", url, tmp)
        shutil.rmtree(path, ignore_errors=True)
        os.rename(tmp, path)

    set_commit_times(path)
    return git("rev-parse", "HEAD", cwd=path).strip()


def set_commit_times(repo_path):
    """Set the mtime of every tracked file to the commit time of the last first-parent commit touching it."""
    output = git("log", "-z", "--format=%x01%ct", "--name-only", "--no-renames",
                 "--first-parent", "--diff-merges=first-parent", cwd=repo_path)

    #output is a series of "\x01<epoch>\0\n<name>\0<name>\0..." entries, newest commit first
    seen = set()
    for entry in output.split("\x01"):
        if not entry:
            continue
        epoch, _, names = entry.partition("\0")
        commit_time = int(epoch)
        for name in names.lstrip("\n").split("\0"):
            if not name or name in seen:
                continue
            seen.add(name)
            path = os.path.join(repo_path, name)
            try:
                if int(os.path.getmtime(path)) != commit_time:
                    os.utime(path, (commit_time, commit_time))
            except FileNotFoundError:
                pass  # deleted in a later commit


def write_status(status):
    tmp = status_file() + ".tmp"
    with open(tmp, "w") as f:
        json.dump(status, f, indent=2)
    os.replace(tmp, status_file())


def read_status():
    try:
        with open(status_file()) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def sync_all():
    """Sync every configured repository; one failure does not stop the others. Returns True if all succeeded."""
    os.makedirs(settings.DATA_DIR, exist_ok=True)
    started = time.time()
    repos = {}

    for name in settings.config["repositories"]:
        try:
            head = sync_repository(name)
            repos[name] = {"ok": True, "head": head}
            log.info("synced %s at %s", name, head[:12])
        except Exception as e:
            repos[name] = {"ok": False, "error": str(e)}
            log.error("failed to sync %s: %s", name, e)

    ok = all(r["ok"] for r in repos.values())
    write_status({
        "finished": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "duration_seconds": round(time.time() - started, 1),
        "ok": ok,
        "repositories": repos,
    })
    log.info("sync finished in %.1fs (%s)", time.time() - started, "ok" if ok else "with errors")
    return ok


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    sys.exit(0 if sync_all() else 1)
