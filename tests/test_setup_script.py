"""
Tests for setup.sh: which SECRET_KEY values it accepts, and that it reports
success only when the backend answers.

The script runs in a temporary copy. Stubs replace docker, docker-compose and
sleep, so no container is started or touched.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = "your-secret-key-change-in-production"


@pytest.fixture
def setup(tmp_path):
    """Return a function that runs setup.sh with the given backend/.env and backend state."""
    (tmp_path / "backend").mkdir()
    shutil.copy(ROOT / "setup.sh", tmp_path)
    shutil.copy(ROOT / "backend" / ".env.example", tmp_path / "backend")
    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name in ("docker", "docker-compose", "sleep"):
        stub = stubs / name
        # Only the check whether the backend answers can fail
        stub.write_text(
            '#!/bin/sh\necho "$(basename "$0") $*" >> "$CALLS"\n'
            'case "$*" in "exec -T backend"*) exit "$BACKEND_EXIT";; esac\n'
        )
        stub.chmod(0o755)

    def run(env_file=None, backend_answers=True):
        """Run the script; return its result and the commands it called."""
        if env_file is not None:
            (tmp_path / "backend" / ".env").write_text(env_file)
        calls = tmp_path / "calls"
        calls.write_text("")
        result = subprocess.run(
            ["bash", "setup.sh"], cwd=tmp_path, capture_output=True, text=True, timeout=60,
            env={
                "PATH": f"{stubs}:{os.environ['PATH']}",
                "CALLS": str(calls),
                "BACKEND_EXIT": "0" if backend_answers else "1",
            },
        )
        return result, calls.read_text()

    run.env_path = tmp_path / "backend" / ".env"
    return run


@pytest.mark.parametrize("env_file", [
    "",
    "LOG_LEVEL=INFO\n",
    "SECRET_KEY=\n",
    'SECRET_KEY=""\n',
    "SECRET_KEY=   # set me\n",
    "# SECRET_KEY=abc\n",
    f"SECRET_KEY={EXAMPLE}\n",
    f'SECRET_KEY="{EXAMPLE}"\n',
    f"export SECRET_KEY = '{EXAMPLE}' \r\n",
    f"SECRET_KEY=abc\nSECRET_KEY={EXAMPLE}\n",
])
def test_setup_refuses_an_env_file_without_a_real_key(setup, env_file):
    """A missing, empty or example key stops the script before it starts anything."""
    result, calls = setup(env_file)
    assert result.returncode == 1
    assert "SECRET_KEY" in result.stdout
    assert "Setup complete" not in result.stdout
    assert "docker-compose" not in calls


@pytest.mark.parametrize("env_file", [
    "SECRET_KEY=" + "0f" * 32 + "\n",
    'export SECRET_KEY="' + "0f" * 32 + '"  # random\n',
])
def test_setup_accepts_a_real_key(setup, env_file):
    """A real key passes, and the file is left as it is."""
    result, _ = setup(env_file)
    assert result.returncode == 0
    assert "Setup complete" in result.stdout
    assert setup.env_path.read_text() == env_file


def test_setup_creates_an_env_file_that_it_accepts(setup):
    """Without backend/.env the script writes one with a random key."""
    assert setup()[0].returncode == 0
    assert EXAMPLE not in setup.env_path.read_text()
    assert setup()[0].returncode == 0


def test_setup_fails_when_the_backend_does_not_answer(setup):
    """The script does not report success while the backend is down."""
    result, calls = setup("SECRET_KEY=" + "0f" * 32 + "\n", backend_answers=False)
    assert result.returncode == 1
    assert "The backend did not start" in result.stdout
    assert "Setup complete" not in result.stdout
    assert calls.count("exec -T backend") == 30
