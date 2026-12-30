"""Shared fixtures. Tests never touch the network or your personal files."""

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent

AI_JD = (
    "We are hiring an AI Engineer to build LLM agents and multi-agent orchestration in Python "
    "with FastAPI. 2+ years of experience. Payments and fraud risk domain. MCP and RAG a plus."
)


@pytest.fixture()
def example_profile():
    return yaml.safe_load((ROOT / "profile" / "master_profile.example.yaml").read_text())


@pytest.fixture()
def sandbox(tmp_path, monkeypatch):
    """A throwaway repo root: committed config + example profile, no personal files."""
    import shutil

    for rel in ["config.yaml", "data/target_companies.yaml", "profile/master_profile.example.yaml", "templates"]:
        src, dst = ROOT / rel, tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, dst) if src.is_dir() else shutil.copy(src, dst)
    (tmp_path / "data" / "target_companies.yaml").write_text("companies: []\n")
    # engineering targeting used throughout the tests (config.yaml itself is generic)
    shutil.copy(ROOT / "tests" / "fixtures" / "test_targeting.yaml", tmp_path / "config.local.yaml")
    return tmp_path


def targeted_config():
    """load_config() for the repo, plus the test targeting (independent of anyone's personal files)."""
    from jobpilot.config import load_config, merge, normalise_home

    fx = yaml.safe_load((ROOT / "tests" / "fixtures" / "test_targeting.yaml").read_text())
    return normalise_home(merge(load_config(), fx), fx)
