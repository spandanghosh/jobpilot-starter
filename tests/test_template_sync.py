"""Owner fix -> template -> a person's copy: the update brings engine fixes and nothing else."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def _git(cwd, *a):
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@x", *a], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def _repo(path, files):
    path.mkdir()
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "init")


def test_update_brings_engine_fixes_and_keeps_your_files(tmp_path):
    tpl, mine = tmp_path / "tpl", tmp_path / "mine"
    base = {"jobpilot/a.py": "v1\n", "scripts/old.sh": "x\n", ".github/workflows/w.yml": "w1\n"}
    _repo(tpl, base)
    _repo(mine, {**base, "me/identity.yaml": "mine\n"})
    (mine / "scripts").mkdir(exist_ok=True)
    shutil.copy(ROOT / "scripts" / "update_from_template.sh", mine / "scripts" / "update_from_template.sh")
    _git(mine, "add", "-A")
    _git(mine, "commit", "-q", "-m", "script")
    shutil.copy(ROOT / "scripts" / "update_from_template.sh", tpl / "scripts" / "update_from_template.sh")
    (tpl / "jobpilot" / "a.py").write_text("v2\n")
    (tpl / "scripts" / "old.sh").unlink()
    (tpl / ".github" / "workflows" / "w.yml").write_text("w2\n")
    _git(tpl, "add", "-A")
    _git(tpl, "commit", "-q", "-m", "fix")

    run = ["bash", "scripts/update_from_template.sh", str(tpl)]
    br = subprocess.run(run, cwd=mine, check=True, capture_output=True, text=True).stdout.strip()
    assert br.startswith("jobpilot-update-")
    assert (mine / "jobpilot" / "a.py").read_text() == "v2\n"
    assert not (mine / "scripts" / "old.sh").exists()
    assert (mine / "me" / "identity.yaml").read_text() == "mine\n"
    assert (mine / ".github" / "workflows" / "w.yml").read_text() == "w1\n"  # workflows: by hand

    _git(mine, "checkout", "-q", "main")
    _git(mine, "merge", "-q", "--ff-only", br)
    again = subprocess.run(run, cwd=mine, check=True, capture_output=True, text=True).stdout.strip()
    assert again == "UP_TO_DATE"
    assert _git(mine, "rev-parse", "--abbrev-ref", "HEAD") == "main"


def test_export_drops_the_owner_only_publish_workflow():
    text = (ROOT / "scripts" / "export_template.sh").read_text()
    assert "publish-template.yml" in text
