"""Checks for the bundled engine dependency compatibility gate."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("engine_deps", ROOT / "app/scripts/check-engine-deps.py")
engine_deps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine_deps)


def project(tmp_path, dependency):
    path = tmp_path / "pyproject.toml"
    path.write_text('[project]\ndependencies = [' + repr(dependency) + ']\n')
    return path


def test_project_dependency_must_match_locked_version(tmp_path, monkeypatch):
    lock = tmp_path / "lock.txt"
    lock.write_text("demo==1.0 --hash=sha256:123\n")
    monkeypatch.setattr(engine_deps.importlib.metadata, "version", lambda name: "1.0")
    engine_deps.check(project(tmp_path, "demo>=1"), lock)
    with pytest.raises(ValueError, match="does not match"):
        engine_deps.check(project(tmp_path, "demo>=2"), lock)
    with pytest.raises(ValueError, match="missing from lock"):
        engine_deps.check(project(tmp_path, "other>=1"), lock)


def test_project_git_source_must_match_verified_commit(tmp_path, monkeypatch):
    lock = tmp_path / "lock.txt"
    lock.write_text("turingscreencli==0.1.0 --hash=sha256:123\n")
    monkeypatch.setattr(engine_deps.importlib.metadata, "version", lambda name: "0.1.0")
    source = engine_deps.VCS_SOURCES["turingscreencli"]
    engine_deps.check(project(tmp_path, f"turingscreencli @ {source}"), lock)
    with pytest.raises(ValueError, match="source differs"):
        engine_deps.check(project(tmp_path, f"turingscreencli @ {source}0"), lock)


def test_build_requirements_must_match_locked_versions(tmp_path, monkeypatch):
    lock = tmp_path / "lock.txt"
    lock.write_text("setuptools==80.0 --hash=sha256:123\nwheel==1.0 --hash=sha256:456\n")
    path = tmp_path / "pyproject.toml"
    monkeypatch.setattr(engine_deps.importlib.metadata, "version", lambda name: {"setuptools": "80.0", "wheel": "1.0"}[name])
    path.write_text('[build-system]\nrequires = ["setuptools>=68", "wheel"]\n')
    engine_deps.check(path, lock, build=True)
    path.write_text('[build-system]\nrequires = ["setuptools>=81", "wheel"]\n')
    with pytest.raises(ValueError, match="does not match"):
        engine_deps.check(path, lock, build=True)
    path.write_text('[build-system]\nrequires = ["other"]\n')
    with pytest.raises(ValueError, match="missing from lock"):
        engine_deps.check(path, lock, build=True)


def test_dependency_names_use_pep503_normalization(tmp_path, monkeypatch):
    lock = tmp_path / "lock.txt"
    lock.write_text("demo-package==1.0 --hash=sha256:123\n")
    monkeypatch.setattr(engine_deps.importlib.metadata, "version", lambda name: "1.0")
    engine_deps.check(project(tmp_path, "Demo._Package>=1"), lock)
