"""Append-only JSONL 会话持久化与容错恢复单元测试。"""

import time
from pathlib import Path

import pytest

from app.session import SessionStore


def test_session_store_create_append_and_load(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    sid = store.create_session(
        session_id="s1",
        initial_messages=[{"role": "system", "content": "sys"}],
    )
    store.append_message(sid, {"role": "user", "content": "北京天气"})
    store.append_message(sid, {"role": "assistant", "content": "晴，20℃"})

    loaded = store.load_messages(sid)
    assert loaded == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "北京天气"},
        {"role": "assistant", "content": "晴，20℃"},
    ]


def test_session_store_replays_from_latest_snapshot(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    sid = store.create_session(
        session_id="s2",
        initial_messages=[{"role": "system", "content": "sys"}],
    )
    store.append_message(sid, {"role": "user", "content": "旧问题1"})
    store.append_message(sid, {"role": "assistant", "content": "旧回答1"})
    store.append_snapshot(
        sid,
        [
            {"role": "system", "content": "sys"},
            {"role": "system", "content": "[历史对话滚动摘要]\n已问过旧问题1"},
        ],
    )
    store.append_message(sid, {"role": "user", "content": "新问题2"})

    loaded = store.load_messages(sid)
    assert [m["content"] for m in loaded] == [
        "sys",
        "[历史对话滚动摘要]\n已问过旧问题1",
        "新问题2",
    ]


def test_session_store_skips_corrupted_truncated_lines(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    sid = store.create_session(
        session_id="s3",
        initial_messages=[{"role": "system", "content": "sys"}],
    )
    store.append_message(sid, {"role": "user", "content": "第一句"})

    path = store.session_path(sid)
    with path.open("a", encoding="utf-8") as fh:
        fh.write('{"type": "message", "message": {"role": "user", "content": "半截\n')
        fh.write("not-json-at-all\n")

    store.append_message(sid, {"role": "assistant", "content": "恢复后的回复"})

    loaded = store.load_messages(sid)
    assert [m["content"] for m in loaded] == ["sys", "第一句", "恢复后的回复"]


def test_session_store_lists_sessions_and_resolves_last(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    store.create_session(session_id="old", initial_messages=[{"role": "system", "content": "sys"}])
    store.append_message("old", {"role": "user", "content": "较早的会话问题"})
    time.sleep(0.02)
    store.create_session(session_id="new", initial_messages=[{"role": "system", "content": "sys"}])
    store.append_message("new", {"role": "user", "content": "最新的会话问题"})

    sessions = store.list_sessions(limit=5)
    assert [s.session_id for s in sessions] == ["new", "old"]
    assert sessions[0].preview == "最新的会话问题"
    assert sessions[0].message_count == 2
    assert store.resolve_session_id("last") == "new"

    with pytest.raises(FileNotFoundError):
        store.resolve_session_id("missing")

    with pytest.raises(ValueError):
        store.session_path("../escape")
