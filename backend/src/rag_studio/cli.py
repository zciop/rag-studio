"""`rag-studio` 명령: DB 마이그레이션 후 127.0.0.1:8765에서 앱을 띄우고 브라우저를 연다.

`rag-studio core …`는 서버 없이 이 PC 데이터로 바로 실행하고(v6 F02), `rag-studio api …`는 켜 둔 앱을 부른다.
`rag-studio table-check <pdf>` 서브커맨드는 앱을 띄우지 않고 오프라인 표 안전 검사 리포트만 낸다(runtime.table_check).
"""

from __future__ import annotations

import argparse
import sys
import threading
import webbrowser
from pathlib import Path

from .settings import Mode, Settings
from .storage.migrate import upgrade


def main(argv: list[str] | None = None) -> None:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] == "plugin":
        code = plugin_cli(args_list[1:])
        if code:
            raise SystemExit(code)
        return
    if args_list and args_list[0] == "acceptance":
        code = acceptance_cli(args_list[1:])
        if code:
            raise SystemExit(code)
        return
    if args_list and args_list[0] == "core":
        code = core_cli(args_list[1:])
        if code:
            raise SystemExit(code)
        return
    if args_list and args_list[0] == "api":
        code = api_cli(args_list[1:])
        if code:
            raise SystemExit(code)
        return
    if args_list and args_list[0] == "table-check":
        from .runtime.table_check import cli as table_check_cli

        code = table_check_cli(args_list[1:])
        if code:
            raise SystemExit(code)
        return
    ap = argparse.ArgumentParser(
        prog="rag-studio",
        description="RAG Studio 로컬 실행",
        epilog="표 안전 검사: rag-studio table-check <pdf> · 켜 둔 앱 부르기: rag-studio api --help",
    )
    ap.add_argument("--no-browser", action="store_true", help="브라우저를 열지 않음")
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--local", action="store_true", help="클라우드 DB 환경 변수를 무시하고 로컬 SQLite로 실행")
    ap.add_argument("--migrate-only", action="store_true", help="DB 마이그레이션만 실행")
    ap.add_argument("--recover-legacy-db", action="store_true", help="0011 SQLite 누락 원장을 별도 복사본에서만 복구")
    args = ap.parse_args(args_list)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]

    overrides: dict[str, object] = {"port": args.port} if args.port is not None else {}
    if args.local:
        overrides.update(mode=Mode.LOCAL, database_url="", host="127.0.0.1", run_worker=True)
    settings = Settings.from_env(**overrides)
    if not 1 <= settings.port <= 65535:
        ap.error("포트는 1~65535 사이여야 해요")
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    if args.recover_legacy_db:
        if not args.local or args.migrate_only:
            ap.error("--local과 함께 사용하고 --migrate-only는 제외하세요")
        from .storage.legacy_recovery import recover_0011_copy

        try:
            recovered = recover_0011_copy(settings.data_dir / "app.db")
        except (ValueError, OSError) as exc:
            ap.error(str(exc))
        print(f"복구 DB 복사본: {recovered} (원본 app.db 보존, 자동 교체 안 함)")
        return
    upgrade(settings.database_url)
    if args.migrate_only:
        print(f"마이그레이션 완료 ({'SQLite' if settings.is_sqlite else 'PostgreSQL'})")
        return

    import uvicorn

    from .app import create_app

    url = f"http://{settings.host}:{settings.port}/"
    print(f"RAG Studio: {url}  (데이터 폴더: {settings.data_dir})")
    if not args.no_browser:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    # 로컬 서버 앞에는 프록시가 없다. 요청이 적어 온 X-Forwarded-*를 믿지 않는다.
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="info", proxy_headers=False)


def plugin_cli(argv: list[str]) -> int:
    """내보낸 플러그인 패키지를 이 PC 폴더에 설치·갱신·제거·목록.

    계약 검사를 통과한 것만 놓고, 패키지 코드는 실행하지 않는다."""
    import json
    from pathlib import Path

    from .application import plugin_install as pi

    ap = argparse.ArgumentParser(prog="rag-studio plugin", description="내보낸 플러그인 패키지 설치 관리")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("install", "remove", "list"):
        p = sub.add_parser(name)
        if name == "install":
            p.add_argument("package", type=Path, help="내보낸 패키지 폴더(plugin.json이 있는 곳)")
        if name == "remove":
            p.add_argument("name")
        p.add_argument("--target", type=Path, required=True, help="설치할 폴더(예: 에이전트의 skills 폴더)")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    try:
        if args.cmd == "install":
            out: object = pi.install(args.package, args.target)
        elif args.cmd == "remove":
            out = pi.remove(args.name, args.target)
        else:
            out = pi.installed(args.target)
    except pi.InstallError as exc:
        print(
            json.dumps({"error": exc.code, "message": exc.message, "details": exc.details}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 1
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _commands(ap: argparse.ArgumentParser) -> None:
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("projects", help="프로젝트 목록")
    ev = sub.add_parser("evaluations", help="프로젝트의 평가 목록")
    ev.add_argument("project")
    bd = sub.add_parser("breakdown", help="평가를 유형 또는 언어 방향별로 나눈 지표")
    bd.add_argument("project")
    bd.add_argument("evaluation")
    bd.add_argument("--by", choices=["type", "language"], default="type")
    ask = sub.add_parser("ask", help="질문하기(유료 모델은 화면에서 승인해야 해요)")
    ask.add_argument("project")
    ask.add_argument("question")
    ask.add_argument("--mode", choices=["answer", "retrieve"], default="answer")


def _run_commands(c: object, args: argparse.Namespace) -> int:
    import json

    from .sdk import StudioClient, StudioError

    assert isinstance(c, StudioClient)
    try:
        if args.cmd == "projects":
            out = c.projects()
        elif args.cmd == "evaluations":
            out = c.evaluations(args.project)
        elif args.cmd == "breakdown":
            out = c.breakdown(args.project, args.evaluation, args.by)
        else:
            out = c.ask(args.project, args.question, mode=args.mode)
    except (StudioError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]


def acceptance_cli(argv: list[str]) -> int:
    """v6 인수 측정: 목록·양식·채점. 채점한 입력을 --save 폴더에 두면 추적표가 다시 채점해 인수를 정한다."""
    import json

    from .application import acceptance_kits as kits

    ap = argparse.ArgumentParser(prog="rag-studio acceptance", description="v6 기능별 인수 측정")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="기능별 인수 기준과 필요한 것")
    tp = sub.add_parser("template", help="채울 양식(JSON)")
    tp.add_argument("feature")
    sc = sub.add_parser("score", help="측정 자료 채점")
    sc.add_argument("file", type=Path)
    sc.add_argument("--save", type=Path, default=None, help="입력을 <폴더>/<기능>.json으로 둔다(근거일 때만)")
    args = ap.parse_args(argv)
    _utf8()
    try:
        if args.cmd == "list":
            out: object = kits.catalog()
        elif args.cmd == "template":
            out = kits.template(args.feature)
        else:
            payload = json.loads(args.file.read_text(encoding="utf-8"))
            out = kits.score(payload)
            if args.save is not None:
                if not out["evidence"]:  # type: ignore[index]
                    print(
                        json.dumps(
                            {"error": "근거가 아닌 자료(sample·synthetic·문항 부족)는 저장하지 않아요"},
                            ensure_ascii=False,
                        ),
                        file=sys.stderr,
                    )
                    return 1
                args.save.mkdir(parents=True, exist_ok=True)
                (args.save / f"{payload['kit']}.json").write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
    except kits.KitError as exc:
        print(json.dumps({"error": exc.code, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    except (OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": "READ_FAILED", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def core_cli(argv: list[str], settings: Settings | None = None) -> int:
    """서버·화면 없이 이 PC의 Studio 데이터로 바로 실행한다(v6 F02). 결과는 `rag-studio api`와 같은 JSON이다.

    이미 있는 데이터 폴더만 연다. 새로 만들거나 마이그레이션하지 않고, 작업 실행기(worker)를 띄우지 않는다.
    비용 확인·외부 전송 승인은 보내지 않는다.
    """
    import json

    from fastapi.testclient import TestClient

    from .app import create_app
    from .sdk import StudioClient
    from .storage.migrate import is_current

    ap = argparse.ArgumentParser(prog="rag-studio core", description="서버 없이 이 PC의 Studio 데이터로 바로 실행한다")
    ap.add_argument("--data-dir", type=Path, default=None, help="Studio 데이터 폴더(기본: 앱과 같은 곳)")
    _commands(ap)
    args = ap.parse_args(argv)
    _utf8()
    if settings is None:
        overrides: dict[str, object] = {"mode": Mode.LOCAL, "database_url": "", "run_worker": False}
        if args.data_dir is not None:
            overrides["data_dir"] = args.data_dir
        settings = Settings.from_env(**overrides)

    def fail(message: str) -> int:
        print(json.dumps({"error": message}, ensure_ascii=False), file=sys.stderr)
        return 2

    if settings.mode != Mode.LOCAL or settings.run_worker:
        return fail("core는 이 PC 데이터에서 작업 실행기 없이만 실행해요")
    if settings.is_sqlite and not (settings.data_dir / "app.db").is_file():
        return fail(f"Studio 데이터가 없어요: {settings.data_dir}")
    if not is_current(settings.database_url):
        return fail("데이터가 이 버전보다 오래됐어요. 먼저 rag-studio --migrate-only로 맞추세요")
    app = create_app(settings)
    try:
        with TestClient(app, base_url="http://127.0.0.1/api/v1", follow_redirects=False) as http:
            return _run_commands(StudioClient.over(http), args)
    finally:
        app.state.db.engine.dispose()


def api_cli(argv: list[str], client: object | None = None) -> int:
    """켜 둔 RAG Studio를 SDK로 부른다. 결과는 JSON으로 출력한다. 비용 확인·외부 전송 승인은 보내지 않는다."""
    from .sdk import StudioClient

    ap = argparse.ArgumentParser(prog="rag-studio api", description="실행 중인 RAG Studio(이 PC)를 명령줄에서 부른다")
    ap.add_argument("--url", default="http://127.0.0.1:8765", help="이 PC의 Studio 주소")
    _commands(ap)
    args = ap.parse_args(argv)
    _utf8()
    try:
        c = client if client is not None else StudioClient(args.url)
    except ValueError as exc:
        ap.error(str(exc))
    assert isinstance(c, StudioClient)
    try:
        return _run_commands(c, args)
    finally:
        if client is None:
            c.close()


if __name__ == "__main__":
    main()
