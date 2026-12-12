import json
from datetime import datetime, timedelta, timezone

from quotacanvas import history_export
from quotacanvas.history import History

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)

def test_summary_excludes_future_but_export_keeps_it(tmp_path):
    history = History(tmp_path / 'history.jsonl')
    reset = NOW + timedelta(days=1)
    def sample(at, used, key='p:k'):
        return json.dumps({'w': key, 't': at.isoformat(), 'u': used, 'r': reset.isoformat()})
    history.path.write_text('\n'.join([sample(NOW-timedelta(hours=2), 10), sample(NOW, 20), sample(NOW+timedelta(hours=2), 90), sample(NOW+timedelta(hours=2), 99, 'future:only')])+'\n')
    history.periods.path.write_text('\n'.join(json.dumps({'window_id': 'p:k', 'closed_at': at.isoformat(), 'used': used}) for at, used in [(NOW, 30), (NOW+timedelta(hours=1), 80)])+'\n')
    rows = history_export.summarize(history, NOW)
    assert len(rows) == 1
    assert rows[0]['latest_used_percent'] == 20
    assert rows[0]['change_percent'] == 10
    assert rows[0]['average_per_day'] == 120
    assert rows[0]['previous_used_percent'] == 30
    assert len(history_export.export_payload(history, NOW)['samples']) == 4
    assert len(history_export.export_payload(history, NOW)['periods']) == 2

