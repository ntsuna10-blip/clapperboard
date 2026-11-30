from contextlib import closing
from datetime import datetime
from uuid import uuid4

import pytest

from gpu_guard import GPUReading, GPUResourceGuard, TAIWAN
from host_admission import HostAdmission
from receipts import Receipts
import local_writing


def test_strict_claim_preserves_foreign_terminal_slot(tmp_path):
    host = HostAdmission(tmp_path / 'host.sqlite3', pressure=lambda: None)
    now = datetime(2026, 11, 22, 15, tzinfo=TAIWAN).timestamp()
    guards = [GPUResourceGuard(Receipts.open(tmp_path / name).db_uri,
              lambda: GPUReading(12227, 11000), lambda: now, host=host)
              for name in ('first', 'second')]
    old, new = str(uuid4()), str(uuid4())
    assert guards[0].admit(old, old, 8000, 60) == 'CLAIMED'
    assert not host.release_own_terminal(guards[0].db_uri, old, old)
    assert guards[0].resolve_terminal(old, old, 'COMPLETED')
    with closing(guards[1].connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        assert guards[1].reserve(db, new, new, 8000, 60, strict_empty=True) == 'HOST_BUSY'
    with closing(host.connect()) as db:
        assert db.execute('SELECT operation_id FROM host_active').fetchone() == (old,)
    assert not host.release_own_terminal(guards[1].db_uri, old, old)
    assert host.release_own_terminal(guards[0].db_uri, old, old)
    with closing(host.connect()) as db:
        assert db.execute('SELECT operation_id FROM host_active').fetchone() is None


def test_unconfirmed_worker_descendants_leave_lease_untouched(monkeypatch):
    class Guard:
        def admit_local_review(self, *args, **kwargs):
            return 'CLAIMED'
        def resolve_terminal(self, *args):
            pytest.fail('must retain unverified lease')
    monkeypatch.setattr(local_writing, 'verify', lambda profile: None)
    monkeypatch.setattr(local_writing, 'decoder_job_only_self', lambda lease: False)
    monkeypatch.setattr(local_writing.subprocess, 'Popen', lambda *a, **k: (_ for _ in ()).throw(OSError()))
    with pytest.raises(RuntimeError, match='descendants'):
        local_writing.run_one({'binary': __import__('pathlib').Path('server'), 'model': 'm',
                               'alias': 'a', 'context': 1, 'extra': [], 'mib': 1},
                              Guard(), str(uuid4()), {'input': '', 'instructions': ''})
