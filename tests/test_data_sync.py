import os, subprocess
import xml.etree.ElementTree as ET

import pytest

import data_sync
import generate_oai_xml as g
import settings
import webapp

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "data", "vamve", "06_01_008136.xml")

NS = {"oai": g.OAI_NS}

T1 = "2020-01-01T00:00:00Z"
T2 = "2022-06-01T00:00:00Z"
T3 = "2024-03-15T12:30:00Z"
EPOCH = {T1: 1577836800, T2: 1654041600, T3: 1710505800}


def run(*args, cwd, date=None):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.org",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.org")
    if date:
        env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    subprocess.run(args, cwd=cwd, env=env, check=True, capture_output=True)


class Remote:
    """A bare repository standing in for github.com/dplava/<name>, plus a working copy to commit from."""

    def __init__(self, org_dir, name, tmp_path):
        self.bare = org_dir / f"{name}.git"
        run("git", "init", "-q", "--bare", "-b", "main", str(self.bare), cwd=tmp_path)
        self.work = tmp_path / f"work-{name}"
        run("git", "clone", "-q", str(self.bare), str(self.work), cwd=tmp_path)
        run("git", "checkout", "-q", "-b", "main", cwd=self.work)

    def write(self, relpath):
        path = self.work / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        text = open(FIXTURE).read().replace("06_01_008136", relpath)  # unique content per file
        path.write_text(text)

    def commit(self, date, message="change"):
        run("git", "add", "-A", cwd=self.work)
        run("git", "commit", "-q", "-m", message, cwd=self.work, date=date)

    def push(self, force=False):
        run("git", "push", "-q", *(["--force"] if force else []), "origin", "main", cwd=self.work)


@pytest.fixture
def env(tmp_path, monkeypatch):
    org = tmp_path / "github"
    org.mkdir()
    data = tmp_path / "data"
    monkeypatch.setattr(settings, "DATA_DIR", str(data))
    monkeypatch.setattr(g, "DATA_DIR", str(data))
    monkeypatch.setitem(settings.config, "github_org_url", str(org))
    monkeypatch.setitem(settings.config, "repositories", ["alpha"])
    return org, data, tmp_path


def mtime(path):
    return int(os.path.getmtime(path))


def test_clone_sets_commit_times(env):
    org, data, tmp = env
    r = Remote(org, "alpha", tmp)
    r.write("coll/a.xml"); r.write("coll/b.xml")
    r.commit(T1)
    (r.work / "coll/b.xml").write_text(open(r.work / "coll/b.xml").read() + "\n")
    r.commit(T2)
    r.push()

    assert data_sync.sync_all()
    assert mtime(data / "alpha/coll/a.xml") == EPOCH[T1]
    assert mtime(data / "alpha/coll/b.xml") == EPOCH[T2]
    assert not any(p.name.endswith(".cloning") for p in data.iterdir())


def test_update_modify_delete_and_untouched(env):
    org, data, tmp = env
    r = Remote(org, "alpha", tmp)
    for f in ("a", "b", "c"):
        r.write(f"coll/{f}.xml")
    r.commit(T1); r.push()
    assert data_sync.sync_all()

    (r.work / "coll/b.xml").write_text(open(r.work / "coll/b.xml").read() + "\n")
    (r.work / "coll/c.xml").unlink()
    r.write("coll/d.xml")
    r.commit(T3); r.push()
    assert data_sync.sync_all()

    assert mtime(data / "alpha/coll/a.xml") == EPOCH[T1]
    assert mtime(data / "alpha/coll/b.xml") == EPOCH[T3]
    assert mtime(data / "alpha/coll/d.xml") == EPOCH[T3]
    assert not (data / "alpha/coll/c.xml").exists()


def test_merged_branch_is_dated_by_merge(env):
    org, data, tmp = env
    r = Remote(org, "alpha", tmp)
    r.write("coll/a.xml"); r.commit(T1)
    run("git", "checkout", "-q", "-b", "partner-work", cwd=r.work)
    r.write("coll/late.xml"); r.commit(T2, "authored long before it was merged")
    run("git", "checkout", "-q", "main", cwd=r.work)
    run("git", "merge", "-q", "--no-ff", "-m", "merge", "partner-work", cwd=r.work, date=T3)
    r.push()

    assert data_sync.sync_all()
    assert mtime(data / "alpha/coll/late.xml") == EPOCH[T3]
    assert mtime(data / "alpha/coll/a.xml") == EPOCH[T1]


def test_force_push_and_local_junk_are_discarded(env):
    org, data, tmp = env
    r = Remote(org, "alpha", tmp)
    r.write("coll/a.xml"); r.commit(T1)
    r.write("coll/oops.xml"); r.commit(T2)
    r.push()
    assert data_sync.sync_all()
    (data / "alpha/coll/stray.xml").write_text("<x/>")

    run("git", "reset", "-q", "--hard", "HEAD~1", cwd=r.work)
    r.push(force=True)
    assert data_sync.sync_all()

    assert (data / "alpha/coll/a.xml").exists()
    assert not (data / "alpha/coll/oops.xml").exists()
    assert not (data / "alpha/coll/stray.xml").exists()


def test_one_failing_repository_does_not_stop_others(env, monkeypatch, caplog):
    org, data, tmp = env
    r = Remote(org, "alpha", tmp)
    r.write("coll/a.xml"); r.commit(T1); r.push()
    monkeypatch.setitem(settings.config, "repositories", ["missing", "alpha"])

    assert data_sync.sync_all() is False
    assert (data / "alpha/coll/a.xml").exists()
    assert any(rec.levelname == "ERROR" and "missing" in rec.message for rec in caplog.records)

    status = data_sync.read_status()
    assert status["ok"] is False
    assert status["repositories"]["alpha"]["ok"] is True
    assert status["repositories"]["missing"]["ok"] is False


def test_healthcheck_reports_sync_status(env):
    org, data, tmp = env
    client = webapp.app.test_client()
    resp = client.get("/healthcheck")
    assert resp.status_code == 200 and resp.json["last_sync"] is None

    r = Remote(org, "alpha", tmp)
    r.write("coll/a.xml"); r.commit(T1); r.push()
    data_sync.sync_all()
    resp = client.get("/healthcheck")
    assert resp.status_code == 200
    assert resp.json["last_sync"]["ok"] is True


def test_endpoint_serves_commit_times_and_sees_each_sync(env):
    org, data, tmp = env
    client = webapp.app.test_client()
    r = Remote(org, "alpha", tmp)
    for f in ("a", "b", "c"):
        r.write(f"coll/{f}.xml")
    r.commit(T1); r.push()
    assert data_sync.sync_all()
    #populate the endpoint's file cache, which the next sync must invalidate
    resp = client.get("/oai?verb=ListIdentifiers&metadataPrefix=dplava")
    assert len(ET.fromstring(resp.data).findall(".//oai:header", NS)) == 3

    (r.work / "coll/b.xml").write_text(open(r.work / "coll/b.xml").read() + "\n")
    (r.work / "coll/c.xml").unlink()
    r.write("coll/d.xml")
    r.commit(T3); r.push()
    assert data_sync.sync_all()

    resp = client.get("/oai?verb=ListIdentifiers&metadataPrefix=dplava")
    headers = {h.findtext("oai:identifier", namespaces=NS): h.findtext("oai:datestamp", namespaces=NS)
               for h in ET.fromstring(resp.data).iterfind(".//oai:header", NS)}
    assert headers == {
        f"{g.PREFIX}:alpha:coll:a": "2020-01-01T00:00:00Z",
        f"{g.PREFIX}:alpha:coll:b": "2024-03-15T12:30:00Z",
        f"{g.PREFIX}:alpha:coll:d": "2024-03-15T12:30:00Z",
    }


def test_status_file_is_not_served_as_a_record(env):
    org, data, tmp = env
    r = Remote(org, "alpha", tmp)
    r.write("a.xml"); r.commit(T1); r.push()
    data_sync.sync_all()
    resp = webapp.app.test_client().get("/oai?verb=ListSets")
    assert [e.text for e in ET.fromstring(resp.data).iterfind(".//oai:setSpec", NS)] == ["alpha"]
