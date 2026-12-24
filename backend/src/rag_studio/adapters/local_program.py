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
        self._writer: threading.Thread | None = None
        self._job: int | None = None  # Windows에서 자식까지 묶어 두는 작업 개체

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
        self._job = _windows_job(process) if os.name == "nt" else None
        return process

    def ask(self, question: str) -> dict[str, Any]:
        if self._process is not None and (self._process.poll() is not None or not self._lines.empty()):
            self.stop()  # 끝났거나 앞 질문에 뒤늦게 덧붙인 줄이 있으면 새로 켠다
        reused = self._process is not None
        try:
            line = self._exchange(question)
        except DomainError as exc:
            # 질문 하나에 답하고 끝나는 프로그램은 끝나는 중에 다음 질문을 받을 수 있다. 그때만 새로 켜서 다시 묻는다.
            if not reused or exc.code != "PROGRAM_EXIT":
                raise
            line = self._exchange(question)
        if len(line) > MAX_LINE:
            self.stop()
            raise _error("EXTERNAL_SIZE", "답 한 줄이 64KB를 넘었어요")
        try:
            result = json.loads(line)
        except (ValueError, UnicodeError, RecursionError) as exc:
            self.stop()  # 줄이 어긋났을 수 있어 다음 질문의 답으로 잘못 읽지 않게 새로 켠다
            raise _error("EXTERNAL_JSON", "답은 JSON 객체 한 줄이어야 해요") from exc
        if not isinstance(result, dict):
            self.stop()
            raise _error("EXTERNAL_JSON", "답은 JSON 객체 한 줄이어야 해요")
        with contextlib.suppress(queue.Empty):
            extra = self._lines.get_nowait()
            self.stop()
            if extra is not None:  # None은 답하고 끝났다는 표시다
                raise _error("EXTERNAL_JSON", "질문 하나에 답을 두 줄 이상 보냈어요")
        return result

    def _exchange(self, question: str) -> bytes:
        process = self._process or self._start()
        assert process.stdin is not None
        data = json.dumps({"question": question}, ensure_ascii=False).encode() + b"\n"
        # 프로그램이 입력을 읽지 않으면 쓰기가 멈춘다. 따로 써서 제한 시간이 그대로 적용되게 한다.
        self._writer = threading.Thread(target=_write, args=(process.stdin, data), daemon=True)
        self._writer.start()
        try:
            line = self._lines.get(timeout=self.timeout)
        except queue.Empty as exc:
            self.stop()
            raise _error("EXTERNAL_TIMEOUT", "프로그램이 제한 시간 안에 답하지 않았어요") from exc
        if line is None:
            self.stop()
            raise _error("PROGRAM_EXIT", f"프로그램이 답하지 않고 끝났어요{self._detail()}")
        return line

    def _detail(self) -> str:
        text = redact(bytes(self._errors).decode("utf-8", errors="replace").strip())[0]
        return f": {text[-300:]}" if text else ""

    def stop(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        if self._writer is not None and self._writer.is_alive():
            _kill_tree(process)  # 쓰는 중에는 닫을 수 없다. 끝내면 쓰기도 풀린다
            self._writer.join(timeout=5)
        if process.stdin is not None:
            with contextlib.suppress(OSError):
                process.stdin.close()
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=1)
        _kill_tree(process)
        if self._job is not None:  # 닫으면 본 프로세스가 이미 끝났어도 남은 자식이 모두 끝난다
            _kernel32().CloseHandle(self._job)
            self._job = None
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=5)


def _kernel32() -> Any:
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


def _windows_job(process: subprocess.Popen[bytes]) -> int | None:
    """핸들을 닫으면 안의 프로세스가 모두 끝나는 작업 개체에 넣는다. 만들지 못하면 taskkill만 쓴다."""
    import ctypes

    k = _kernel32()
    job = k.CreateJobObjectW(None, None)
    if not job:
        return None
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION. LimitFlags는 앞의 LARGE_INTEGER 둘 다음에 있다.
    size = 144 if ctypes.sizeof(ctypes.c_void_p) == 8 else 112
    info = ctypes.create_string_buffer(size)
    ctypes.memmove(ctypes.addressof(info) + 16, (0x2000).to_bytes(4, "little"), 4)  # KILL_ON_JOB_CLOSE
    handle = int(process._handle)  # type: ignore[attr-defined]
    if not k.SetInformationJobObject(job, 9, info, size) or not k.AssignProcessToJobObject(job, handle):
        k.CloseHandle(job)
        return None
    return int(job)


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


def _write(stream: IO[bytes], data: bytes) -> None:
    with contextlib.suppress(OSError, ValueError):  # 프로그램이 먼저 끝났으면 읽는 쪽이 알린다
        stream.write(data)
        stream.flush()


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
