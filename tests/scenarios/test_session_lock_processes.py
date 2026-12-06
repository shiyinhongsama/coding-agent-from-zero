import os
import subprocess
import sys
from pathlib import Path

PROGRAM = r"""
import sys
from pathlib import Path

from coding_agent.session_lock import SessionLock

path = Path(sys.argv[1])
mode = sys.argv[2]
lock = SessionLock(path)
try:
    lock.acquire()
except Exception as exc:
    print(str(exc), file=sys.stderr)
    raise SystemExit(2)

if mode in {"hold", "crash"}:
    print("READY", flush=True)
if mode == "hold":
    sys.stdin.read()
elif mode == "crash":
    sys.stdout.flush()
    os._exit(17)
else:
    lock.release()
"""

PROGRAM = "import os\n" + PROGRAM


def lock_command(lock: Path, mode: str) -> list[str]:
    command = [sys.executable]
    if sys.flags.no_site:
        command.append("-S")
    command.extend(["-c", PROGRAM, str(lock), mode])
    return command


def lock_environment() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    return env


def run_lock_process(lock: Path, mode: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        lock_command(lock, mode),
        env=lock_environment(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )


def test_active_holder_rejects_another_process(tmp_path: Path) -> None:
    lock = tmp_path / "session.jsonl.lock"
    with subprocess.Popen(
        lock_command(lock, "hold"),
        env=lock_environment(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    ) as holder:
        try:
            assert holder.stdout is not None
            assert holder.stdout.readline().strip() == "READY"
            acquired = run_lock_process(lock, "acquire")
            assert acquired.returncode != 0
            assert "写入者" in acquired.stderr
        finally:
            holder.terminate()
            holder.wait(timeout=30)

    acquired = run_lock_process(lock, "acquire")
    assert acquired.returncode == 0, acquired.stdout + acquired.stderr


def test_crashed_holder_does_not_block_next_process(tmp_path: Path) -> None:
    lock = tmp_path / "session.jsonl.lock"
    crashed = run_lock_process(lock, "crash")
    assert crashed.returncode == 17
    acquired = run_lock_process(lock, "acquire")
    assert acquired.returncode == 0, acquired.stdout + acquired.stderr
    assert lock.exists()
