import json
import os
import stat
from datetime import datetime, timedelta, timezone

import pytest

from quotacanvas import history_export
from quotacanvas.history import History, decode_line as decode_sample
from quotacanvas.lastgood import LastGood
from quotacanvas.periods import decode_line as decode_period
from quotacanvas.status import write_status

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)

@pytest.mark.parametrize('field,value', [('w', None), ('u', True), ('r', 'bad'), ('r', False)])
def test_invalid_sample(field, value):
    obj = {'w': 'p:k', 't': NOW.isoformat(), 'u': 1, field: value}
    assert decode_sample(json.dumps(obj)) is None

@pytest.mark.parametrize('field,value', [('window_id', None), ('used', True), ('resets_at', 'bad')])
def test_invalid_period(field, value):
    obj = {'window_id': 'p:k', 'closed_at': NOW.isoformat(), 'used': 1, field: value}
    assert decode_period(json.dumps(obj)) is None

def test_invalid_window_does_not_remove_other_windows(tmp_path):
    window = {'key': 'ok', 'label': 'ok', 'used_percent': 1, 'length': 3600}
    bad = [dict(window, key=None), dict(window, used_percent=True),
           dict(window, resets_at='bad'), dict(window, resets_at='0001-01-01T00:00:00+01:00')]
    (tmp_path / 'last.json').write_text(json.dumps({'p': {'windows': bad + [window]}}))
    assert [w.key for w in LastGood(tmp_path / 'last.json').data['p'].windows] == ['ok']

