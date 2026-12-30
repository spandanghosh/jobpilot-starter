"""The leak gate stops a shareable export that contains the owner's personal details."""

import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("leak_check", Path(__file__).parents[1] / "scripts" / "leak_check.py")
leak_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(leak_check)


def _owner(src: Path):
    (src / "me").mkdir(parents=True)
    (src / "me" / "identity.yaml").write_text("identity:\n  email: jane.q@example.org\n  phone: '+11 98765 43210'\n")
    (src / "profile").mkdir()
    (src / "profile" / "master_profile.yaml").write_text(
        "contact:\n  name: Janeqx Doexyz\n  linkedin: https://linkedin.com/in/janeqx-doexyz\n"
        "experience:\n  - company: Initrode Labs\n    title: Engineer\neducation:\n  - school: Fakeville University\n"
    )


def test_clean_tree_passes(tmp_path):
    src, tree = tmp_path / "src", tmp_path / "tree"
    _owner(src)
    tree.mkdir()
    (tree / "README.md").write_text("A generic job bot. Contact: you@example.com")
    assert leak_check.scan(tree, leak_check.terms(src)) == []


def test_planted_details_fail(tmp_path):
    src, tree = tmp_path / "src", tmp_path / "tree"
    _owner(src)
    tree.mkdir()
    (tree / "a.md").write_text("ex Initrode Labs engineer")
    (tree / "b.txt").write_text("call 98765 43210")
    (tree / "c.yaml").write_text("email: jane.q@example.org")
    hits = leak_check.scan(tree, leak_check.terms(src))
    assert {h.split(":")[0] for h in hits} >= {"a.md", "b.txt", "c.yaml"}
    assert not any("Initrode" in h or "jane" in h for h in hits)  # the report never prints the term


def test_example_placeholders_are_not_personal(tmp_path):
    src, tree = tmp_path / "src", tmp_path / "tree"
    (src / "examples" / "me").mkdir(parents=True)
    (src / "examples" / "me" / "identity.yaml").write_text("identity:\n  email: alex@example.com\n")
    (src / "me").mkdir()
    (src / "me" / "identity.yaml").write_text("identity:\n  email: alex@example.com\n")  # fresh copy: = example
    tree.mkdir()
    (tree / "x.md").write_text("contact alex@example.com")
    assert leak_check.scan(tree, leak_check.terms(src)) == []
