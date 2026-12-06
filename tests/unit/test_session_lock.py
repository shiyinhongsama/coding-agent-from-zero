from pathlib import Path

import pytest

from coding_agent.errors import SessionLockError
from coding_agent.session_lock import SessionLock


def test_lock_rejects_second_holder_and_can_be_reacquired(tmp_path: Path) -> None:
    path = tmp_path / "session.jsonl.lock"
    first = SessionLock(path)
    first.acquire()
    try:
        with pytest.raises(SessionLockError, match="写入者"):
            SessionLock(path).acquire()
    finally:
        first.release()
        first.release()

    second = SessionLock(path)
    second.acquire()
    second.release()
    assert path.exists()
