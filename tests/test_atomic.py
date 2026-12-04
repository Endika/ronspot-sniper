import json
import stat
from pathlib import Path

import pytest

from ronspot_sniper.atomic import write_json_private


def test_the_file_is_written_private_with_the_given_indent(tmp_path):
    path = tmp_path / "data.json"

    write_json_private(path, {"a": 1}, indent=1)

    assert path.read_text() == '{\n "a": 1\n}'
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_it_is_compact_without_an_indent(tmp_path):
    path = tmp_path / "data.json"

    write_json_private(path, {"a": 1})

    assert path.read_text() == '{"a": 1}'


def test_the_new_content_is_staged_next_to_the_old_file(tmp_path, monkeypatch):
    path = tmp_path / "data.json"
    staged: list[str] = []
    real_dump = json.dump

    def spy(obj, stream, **kwargs):
        staged.extend(p.name for p in tmp_path.iterdir() if p.name.startswith(".tmp-"))
        real_dump(obj, stream, **kwargs)

    monkeypatch.setattr(json, "dump", spy)

    write_json_private(path, {})

    assert len(staged) == 1
    assert [p.name for p in tmp_path.iterdir()] == ["data.json"]


def test_a_failed_write_leaves_the_old_file_and_no_debris(tmp_path, monkeypatch):
    path = tmp_path / "data.json"
    path.write_text("old")

    def broken(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(json, "dump", broken)

    with pytest.raises(OSError, match="disk full"):
        write_json_private(path, {})

    assert path.read_text() == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["data.json"]


def test_a_failure_after_the_swap_is_not_masked_by_the_cleanup(tmp_path, monkeypatch):
    path = tmp_path / "data.json"

    def broken(*_args, **_kwargs):
        raise OSError("chmod refused")

    monkeypatch.setattr(Path, "chmod", broken)

    with pytest.raises(OSError, match="chmod refused"):
        write_json_private(path, {})
