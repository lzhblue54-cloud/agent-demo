"""Append-only JSONL 会话持久化存储与断点恢复。"""

import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


def _default_sessions_dir() -> Path:
    return Path(__file__).resolve().parent.parent / ".sessions"


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@dataclass(frozen=True, slots=True)
class SessionInfo:
    """单个历史会话的摘要元数据。"""

    session_id: str
    path: Path
    created_at: str
    updated_at: str
    message_count: int
    preview: str


class SessionStore:
    """基于 Append-only JSONL 的本地会话存储，支持崩溃容错与快照重放。"""

    def __init__(self, sessions_dir: Path | None = None) -> None:
        self.sessions_dir = sessions_dir or _default_sessions_dir()

    @staticmethod
    def generate_session_id() -> str:
        """生成按时间排序且带随机后缀的会话 ID。"""
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        suffix = uuid.uuid4().hex[:4]
        return f"{stamp}-{suffix}"

    def session_path(self, session_id: str) -> Path:
        """返回指定会话 ID 对应的 JSONL 文件路径（防止路径穿越）。"""
        if not session_id or any(sep in session_id for sep in ("/", "\\", "..")):
            raise ValueError(f"非法会话 ID: {session_id}")
        return self.sessions_dir / f"{session_id}.jsonl"

    def _append_record(self, path: Path, record: dict[str, object]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def create_session(
        self,
        session_id: str | None = None,
        *,
        initial_messages: list[dict[str, object]] | None = None,
    ) -> str:
        """创建新会话文件并写入元数据与可选初始快照。"""
        sid = session_id or self.generate_session_id()
        path = self.session_path(sid)
        self._append_record(
            path,
            {"type": "meta", "session_id": sid, "created_at": _now_iso()},
        )
        if initial_messages is not None:
            self.append_snapshot(sid, initial_messages)
        return sid

    def append_message(self, session_id: str, message: dict[str, object]) -> None:
        """追加单条对话消息到会话 JSONL 末尾。"""
        path = self.session_path(session_id)
        self._append_record(
            path,
            {"type": "message", "ts": _now_iso(), "message": message},
        )

    def append_snapshot(
        self, session_id: str, messages: list[dict[str, object]]
    ) -> None:
        """追加完整消息快照（通常在初始化或上下文压缩后调用）。"""
        path = self.session_path(session_id)
        self._append_record(
            path,
            {"type": "snapshot", "ts": _now_iso(), "messages": messages},
        )

    def load_messages(self, session_id: str) -> list[dict[str, object]]:
        """加载会话消息：从最新快照开始重放后续消息，自动跳过损坏或半截行。"""
        path = self.session_path(session_id)
        if not path.is_file():
            raise FileNotFoundError(f"找不到会话 {session_id}")

        messages: list[dict[str, object]] = []
        with path.open("r", encoding="utf-8") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    # 容错处理异常中断导致的半行损坏，避免整份历史失效。
                    continue
                if not isinstance(record, dict):
                    continue

                record_type = record.get("type")
                if record_type == "snapshot":
                    snap = record.get("messages")
                    if isinstance(snap, list):
                        messages = [
                            dict(item) for item in snap if isinstance(item, dict)
                        ]
                elif record_type == "message":
                    msg = record.get("message")
                    if isinstance(msg, dict):
                        messages.append(dict(msg))

        return messages

    def list_sessions(self, *, limit: int = 10) -> list[SessionInfo]:
        """按最近更新时间倒序列出本地会话元数据。"""
        if not self.sessions_dir.is_dir():
            return []

        files = sorted(
            self.sessions_dir.glob("*.jsonl"),
            key=lambda p: (p.stat().st_mtime_ns, p.stem),
            reverse=True,
        )

        infos: list[SessionInfo] = []
        for path in files[:limit]:
            sid = path.stem
            created_at = ""
            preview = ""
            replayed: list[dict[str, object]] = []

            try:
                with path.open("r", encoding="utf-8") as fh:
                    for raw_line in fh:
                        line = raw_line.strip()
                        if not line:
                            continue
                        try:
                            record = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if not isinstance(record, dict):
                            continue
                        rtype = record.get("type")
                        if rtype == "meta" and isinstance(record.get("created_at"), str):
                            created_at = record["created_at"]
                        elif rtype == "snapshot" and isinstance(
                            record.get("messages"), list
                        ):
                            replayed = [
                                dict(m)
                                for m in record["messages"]
                                if isinstance(m, dict)
                            ]
                        elif rtype == "message" and isinstance(
                            record.get("message"), dict
                        ):
                            replayed.append(dict(record["message"]))
            except OSError:
                continue

            for msg in replayed:
                if msg.get("role") == "user" and isinstance(msg.get("content"), str):
                    text = msg["content"].strip().replace("\n", " ")
                    preview = text[:40] + ("..." if len(text) > 40 else "")
                    break

            updated_at = datetime.fromtimestamp(
                path.stat().st_mtime
            ).astimezone().isoformat(timespec="seconds")
            infos.append(
                SessionInfo(
                    session_id=sid,
                    path=path,
                    created_at=created_at or updated_at,
                    updated_at=updated_at,
                    message_count=len(replayed),
                    preview=preview or "(空会话)",
                )
            )

        return infos

    def resolve_session_id(self, ref: str) -> str:
        """将 'last' 或会话 ID 解析为已存在的会话 ID。"""
        if ref == "last":
            sessions = self.list_sessions(limit=1)
            if not sessions:
                raise FileNotFoundError("暂无可恢复的历史会话")
            return sessions[0].session_id

        path = self.session_path(ref)
        if not path.is_file():
            raise FileNotFoundError(f"找不到会话 {ref}")
        return ref
