from pathlib import Path

from quotacanvas.platform_support import process

def test_refresh_allocations_do_not_remove_each_other(tmp_path, monkeypatch):
    monkeypatch.setattr(process.os.path, 'expanduser', lambda path: str(tmp_path))
    first = Path(process.claude_refresh_dir())
    (first / 'in-use').write_text('active')
    second = Path(process.claude_refresh_dir())
    assert first != second
    assert (first / 'in-use').read_text() == 'active'
    assert second.is_dir()

