"""내 PC에서 도는 RAG 프로그램에 질문만 건네고 답을 받는다.

프로그램은 한 번 켜서 줄 단위로 주고받는다. 표준 입력으로 {"question": "..."} 한 줄을 보내면
표준 출력으로 JSON 객체 한 줄을 돌려줘야 한다. 정답·정답 위치·프로젝트 정보는 보내지 않는다.

격리 범위: 셸을 거치지 않고, 빈 임시 폴더에서, 정해 둔 환경 변수만 넘겨 별도 프로세스로 실행한다.
시간과 출력 크기를 제한하고 끝나면 자식 프로세스까지 정리한다. 파일 읽기와 네트워크까지 막지는 않는다.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import signal
import subprocess
import tempfile
import threading
from typing import IO, Any

from ..errors import DomainError
from .redact import redact

MAX_LINE = 64 * 1024
PASS_ENV = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "PATHEXT", "COMSPEC", "LANG", "LC_ALL")


def _error(code: str, message: str) -> DomainError:
    return DomainError(code, message, status_code=422)


class LocalProgram:
    """with 블록 동안 프로그램 하나를 켜 둔다. 실패하면 다음 질문에서 새로 켠다."""

    def __init__(self, command: list[str], env_names: list[str], timeout: float) -> None:
        self.command, self.env_names, self.timeout = command, env_names, timeout
        self.starts = 0
        self._folder: tempfile.TemporaryDirectory[str] | None = None
        self._process: subprocess.Popen[bytes] | None = None
        self._lines: queue.Queue[bytes | None] = queue.Queue(maxsize=4)
        self._errors = bytearray()

    def __enter__(self) -> LocalProgram:
        self._folder = tempfile.TemporaryDirectory(prefix="rs-ext-", ignore_cleanup_errors=True)
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()
        if self._folder is not None:
            self._folder.cleanup()

    def _env(self) -> dict[str, str]:
        assert self._folder is not None
        env = {k: os.environ[k] for k in PASS_ENV if k in os.environ}
        missing = [k for k in self.env_names if not os.environ.get(k)]
        if missing:
            raise _error("EXTERNAL_KEY", f"환경 변수가 설정되지 않았어요: {', '.join(missing)}")
        env |= {k: os.environ[k] for k in self.env_names}
        home = self._folder.name
        return env | {"PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1", "HOME": home, "TEMP": home, "TMP": home}

    def _start(self) -> subprocess.Popen[bytes]:
        assert self._folder is not None
        options: dict[str, Any] = (
            {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
            if os.name == "nt"
            else {"start_new_session": True}
        )
        try:
            process: subprocess.Popen[bytes] = subprocess.Popen[bytes](  # noqa: S603 — 셸 없이 사용자가 저장한 인자 목록만 실행한다
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=self._folder.name,
                env=self._env(),
                **options,
            )
        except (OSError, ValueError) as exc:
            raise _error("PROGRAM_START", f"프로그램을 켜지 못했어요: {type(exc).__name__}") from exc
        self.starts += 1
        self._lines, self._errors = queue.Queue(maxsize=4), bytearray()
        for target, args in (
            (_read_lines, (process.stdout, self._lines)),
            (_read_tail, (process.stderr, self._errors)),
        ):
            threading.Thread(target=target, args=args, daemon=True).start()
        self._process = process
        return process

    def ask(self, question: str) -> dict[str, Any]:
        if self._process is not None and (self._process.poll() is not None or not self._lines.empty()):
            self.stop()  # 끝났거나 앞 질문에 뒤늦게 덧붙인 줄이 있으면 새로 켠다
        process = self._process or self._start()
        assert process.stdin is not None
        try:
            process.stdin.write(json.dumps({"question": question}, ensure_ascii=False).encode() + b"\n")
            process.stdin.flush()
        except OSError as exc:
            self.stop()
            raise _error("PROGRAM_EXIT", f"프로그램이 질문을 받기 전에 끝났어요{self._detail()}") from exc
        try:
            line = self._lines.get(timeout=self.timeout)
        except queue.Empty as exc:
            self.stop()
            raise _error("EXTERNAL_TIMEOUT", "프로그램이 제한 시간 안에 답하지 않았어요") from exc
        if line is None:
            self.stop()
            raise _error("PROGRAM_EXIT", f"프로그램이 답하지 않고 끝났어요{self._detail()}")
        if len(line) > MAX_LINE:
            self.stop()
            raise _error("EXTERNAL_SIZE", "답 한 줄이 64KB를 넘었어요")
        try:
            result = json.loads(line)
        except (ValueError, UnicodeError) as exc:
            self.stop()  # 줄이 어긋났을 수 있어 다음 질문의 답으로 잘못 읽지 않게 새로 켠다
            raise _error("EXTERNAL_JSON", "답은 JSON 객체 한 줄이어야 해요") from exc
        if not isinstance(result, dict):
            self.stop()
            raise _error("EXTERNAL_JSON", "답은 JSON 객체 한 줄이어야 해요")
        if not self._lines.empty():
            self.stop()
            raise _error("EXTERNAL_JSON", "질문 하나에 답을 두 줄 이상 보냈어요")
        return result

    def _detail(self) -> str:
        text = redact(bytes(self._errors).decode("utf-8", errors="replace").strip())[0]
        return f": {text[-300:]}" if text else ""

    def stop(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        if process.stdin is not None:
            with contextlib.suppress(OSError):
                process.stdin.close()
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=1)
        _kill_tree(process)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=5)


def _kill_tree(process: subprocess.Popen[bytes]) -> None:
    """본 프로세스가 먼저 끝나도 남은 자식까지 끝낸다."""
    if os.name == "nt":
        if process.poll() is None:
            subprocess.run(  # noqa: S603
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],  # noqa: S607
                capture_output=True,
                check=False,
            )
        return
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)


def _read_lines(stream: IO[bytes], out: queue.Queue[bytes | None]) -> None:
    try:
        while line := stream.readline(MAX_LINE + 2):
            if line.strip():
                out.put(line, timeout=60)
    except (OSError, ValueError, queue.Full):
        pass
    finally:
        with contextlib.suppress(queue.Full):
            out.put(None, timeout=1)


def _read_tail(stream: IO[bytes], out: bytearray) -> None:
    try:
        while part := stream.read1(4096):  # type: ignore[attr-defined]
            out += part
            del out[:-4096]
    except (OSError, ValueError):
        pass
