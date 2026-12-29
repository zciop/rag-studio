"""내보낸 폴더의 README: 한국어(README.md)와 영어(README.en.md). 명령과 절의 수가 같아야 한다(test_export_release)."""

from __future__ import annotations

from ..storage.models_data import ExportRow


def korean(
    title: str,
    seq: int,
    config_hash: str,
    x: ExportRow,
    include_text: bool,
    cross: bool = False,
    answer_enabled: bool = False,
    local_enabled: bool = False,
    external_enabled: bool = False,
) -> str:
    answer_note = (
        "추출형 답변: POST /answer (question, history). 답변·기권·인용 청크 ID 검증. 외부 API 호출 없음. "
        "include_citation_details=true를 보내면 답 안의 [번호]와 원문 위치를 citation_details로 함께 받아요."
        if answer_enabled
        else "이 패키지는 검색 전용이며 /answer는 지원하지 않아요."
    )
    if local_enabled:
        answer_note = (
            "로컬 LLM: POST /answer. 같은 컴퓨터의 127.0.0.1:11434에 모델을 설치해야 해요. "
            "Docker 내부에서 호스트 Ollama 연결은 지원하지 않아요. 인용 계약 검증은 정답률 보장이 아니에요."
        )
    if external_enabled:
        answer_note = (
            "외부 LLM: POST /answer, confirm_paid=true 및 X-Export-Owner 헤더. "
            "실행 전에 RS_EXPORT_ALLOW_PAID=1, RS_EXPORT_API_KEY, 32자 이상 RS_EXPORT_OWNER_TOKEN, "
            "RS_EXPORT_MAX_CALLS(1~10000)를 직접 설정하세요. 자동 재시도·자동 유료 검증은 없어요. "
            "호출 상한은 단일 프로세스에서만 유지되며 재시작 시 초기화돼요. "
            "공급자 비용 한도는 별도로 설정하세요. 외부 전송 및 과금에 책임이 있어요. "
            "로컬호스트 단일 worker로만 실행하고 공용 인터넷에 노출하지 마세요."
        )
    return f"""# {title}

[English](README.en.md)

RAG Studio에서 평가한 구성(v{seq}, 구성 해시 `{config_hash[:16]}`)을 RAG Studio 없이 실행하는 검색 서버예요.
같은 PipelineSpec(`spec.json`)·같은 실행 엔진(`rag_studio/`)·같은 색인(`index/`)을 써서 Studio와 같은 검색 순위를 내요.

## 실행 (Python 3.12 필요)

uv를 쓰면:

```
uv sync
{"uv run python prepare_models.py" if cross else ""}
uv run uvicorn server:app --port 8000
```

pip만 쓰면(Windows PowerShell):

```
python -m venv .venv
.venv\\Scripts\\python -m pip install -r requirements.txt
{".venv/Scripts/python.exe prepare_models.py" if cross else ""}
.venv\\Scripts\\python -m uvicorn server:app --port 8000
```

macOS·Linux는 `.venv/bin/python`을 쓰세요.
Docker: `docker build -t {x.name.lower()} .` 후 `docker run -p 127.0.0.1:8000:8000 {x.name.lower()}`.

이 서버에는 로그인이 없어서 이 컴퓨터의 주소(127.0.0.1, localhost)로 온 요청만 받아요.
다른 컴퓨터에 열려면 로그인을 확인하는 프록시를 앞에 두고, 그 이름을 `RS_EXPORT_ALLOWED_HOSTS`에 쉼표로 적으세요.

## 사용

- `GET /health` — 상태와 구성 해시
- `POST /query` — `{{"question": "..."}}` → 검색 후보(순위·청크 ID·점수·메타{"·청크 글" if include_text else ""})
- 선택형 프레임워크 연동: 별도 환경에 langchain-core==1.9.2, langgraph==1.2.25 설치 후
  Python에서 `from server import langchain_retriever, langgraph_search`를 사용하세요.
  `langchain_retriever().invoke("질문")`는 Document 목록,
  `langgraph_search().invoke({{"question": "질문"}})`는 검색 결과와 근거 상태를 돌려줘요.
  유료 생성은 자동 실행하지 않아요. 외부 추적과 콜백은 끄고 별도 환경에서 사용하세요.

## 파이썬 코드와 명령줄에서 쓰기

```python
from rag import Rag

rag = Rag()
rag.search("질문", top_k=5)["results"]   # 순위·청크 ID·점수·근거 위치
rag.answer("질문")                        # answer·citations·abstained
```

```
python rag.py search "질문" --top-k 5
python rag.py answer "질문" --json
python rag.py info
python rag.py verify
```

이 폴더에서 실행하세요(다른 폴더의 코드에서는 `sys.path`에 이 폴더를 더하세요). HTTP·MCP와 같은 색인과 코드를
쓰고, `--history "앞선 질문"`으로 대화 맥락을 줄 수 있어요. 외부 LLM 답변은 HTTP 서버에서만 실행해요.
임베딩 모델을 쓰는 구성은 첫 실행 때 모델 파일을 huggingface.co에서 받고, 그 뒤에는 인터넷 없이 돌아요.
질문과 자료는 보내지 않아요. 빈 질문이나 깨진 패키지는 오류(종료 코드 1)로 끝나요.
`verify`는 `fixtures/expected.json`과 순위·근거 위치·답변·인용을 비교하고, 하나라도 다르면 종료 코드 1을 내요.

### EN — use without RAG Studio

The full English guide is [README.en.md](README.en.md).

Python 3.12. Create a virtual environment, `pip install -r requirements.txt`, then from this folder:

```
python rag.py search "your question" --top-k 5
python rag.py answer "your question" --json
python rag.py verify
uvicorn server:app --port 8000   # GET /health, POST /query, POST /answer
```

`from rag import Rag` gives the same results in Python. No RAG Studio install or database is needed, and your
questions and sources stay on this computer. A setup that uses an embedding model downloads the model file from
huggingface.co on the first run; after that it works offline. When the evidence is not enough, `answer` returns
`abstained: true` and `answer: null`. The HTTP server has no sign-in, so it accepts only requests sent to this computer
(127.0.0.1 or localhost). To open it to others, put a proxy with sign-in in front and list its name in
`RS_EXPORT_ALLOWED_HOSTS`. An empty question or a broken package is an error (exit code 1). `verify`
compares ranks, evidence locations, answers and citations with the results saved in Studio.

## MCP 서버로 쓰기 (Claude Code · Cursor · Claude Desktop)

이 패키지에는 로컬 stdio MCP 서버 `mcp_server.py`가 들어 있어요. AI 에이전트가 검색과 근거 기반 답변을
도구로 바로 부를 수 있어요. 공식 Python `mcp` 패키지(MIT)는 선택 의존성이라 기본 설치에는 들어가지 않아요.

uv를 쓰면(설치 없이 한 번에 실행):

```
uv run --with mcp python mcp_server.py
```

pip만 쓰면:

```
python -m pip install -r requirements-mcp.txt
python mcp_server.py
```

`mcp.config.example.json`을 Claude Desktop · Claude Code(`.mcp.json`) · Cursor(`.cursor/mcp.json`)의 MCP 설정에
붙여 넣고 `/ABSOLUTE/PATH/TO/{x.name}` 부분만 이 폴더의 절대 경로로 바꾸세요.

Claude Code CLI:

```
claude mcp add {x.name} -- uv run --with mcp --directory /absolute/path/to/{x.name} python mcp_server.py
```

도구:
- `search_knowledge(query, top_k=5)` — 검색 순위와 문서·리비전·쪽·문자 위치 인용
- `answer_question(query)` — `answer`, `citations`, `abstained`를 돌려줘요. 근거가 부족하거나
  색인만 있는 패키지면 기권해요.
- `package_info()` — 구성 해시·매니페스트 해시·검색 모드·문서 수 (비밀값·API 키 없음)

기본 실행은 표준 입출력(stdio)만 쓰고 외부로 전송하지 않으며, 색인은 읽기만 해요. 외부 LLM(유료) 답변은
MCP 도구에서 호출하지 않아요 — 그 구성은 HTTP 서버의 `/answer`(소유자 인증)를 쓰세요.
`mcp` 패키지가 없으면 설치 방법을 안내하는 메시지를 내고 끝나요.

### EN — MCP server (optional, stdio)

```
uv run --with mcp python mcp_server.py
# or: python -m pip install -r requirements-mcp.txt && python mcp_server.py
```

Paste `mcp.config.example.json` into your Claude Desktop / Claude Code / Cursor MCP config, replace the
placeholder path with this folder's absolute path, and call the `search_knowledge`, `answer_question`,
and `package_info` tools. The server speaks stdio only, is read-only, makes no network requests by default,
and `answer_question` returns `answer`, `citations`, and `abstained` (true when grounded evidence is insufficient).

## 들어 있는 것 / 없는 것

- MCP 서버: `mcp_server.py`(stdio) · `mcp.config.example.json` · `requirements-mcp.txt`(선택 의존성 mcp, MIT)
- 에이전트 Skill: `skills/<이름>/SKILL.md`(name·description 머리말과 실행 안내) · 플러그인 계약 `plugin.json`
  (계약 버전·내보내기 버전·진입점·선언 권한·모든 파일의 SHA256). Studio의 검증이 이 계약을 엄격하게 확인해요.
- 데이터 정책: {"원문 포함(청크 글 포함, 동의함)" if include_text else "색인만 — 청크 글과 원본 문서는 넣지 않았어요"}
- API 키·비밀값은 넣지 않았어요. 파일 목록·해시·의존성 라이선스·모델은 `manifest.json`에 있어요.
- `fixtures/expected.json`: Studio에서 같은 질문으로 낸 검색 순위·근거 위치·답변(독립 실행 검증의 기준).
  평가셋에서 검수한 질문이 최대 10개 들어가요. 최종 시험 질문은 넣지 않아요.
- 자료의 파일 이름은 근거 위치를 보이려고 들어가요. 파일 이름에 알리고 싶지 않은 내용이 없는지 확인하세요.
- Cross-Encoder 모델 파일은 배포하지 않아요. 필요한 구성은 prepare_models.py로
  원본 고정 리비전을 내려받고 파일 해시를 확인하세요.
- {answer_note}
- 근거 위치(문서·리비전·쪽·문자 범위)는 검색과 답변 모두에서 돌려줘요. 외부 답변의 정답률과 과금은 검증하지 않아요.
"""


def english(
    title: str,
    seq: int,
    config_hash: str,
    x: ExportRow,
    include_text: bool,
    cross: bool = False,
    answer_enabled: bool = False,
    local_enabled: bool = False,
    external_enabled: bool = False,
) -> str:
    answer_note = (
        "Extractive answers: POST /answer (question, history). The answer, the abstention and the cited chunk IDs are "
        "checked. No external API is called. Send include_citation_details=true to also get the [number] in the answer "
        "and its place in the source as citation_details."
        if answer_enabled
        else "This package is for search only and does not support answers over HTTP."
    )
    if local_enabled:
        answer_note = (
            "Local LLM: POST /answer. Install the model on the same computer at 127.0.0.1:11434. "
            "Reaching the host's Ollama from inside Docker is not supported. Passing the citation check does not mean "
            "the answer is correct."
        )
    if external_enabled:
        answer_note = (
            "External LLM: POST /answer with confirm_paid=true and the X-Export-Owner header. "
            "Before starting, set RS_EXPORT_ALLOW_PAID=1, RS_EXPORT_API_KEY, RS_EXPORT_OWNER_TOKEN (32 characters or "
            "more) and RS_EXPORT_MAX_CALLS (1 to 10000) yourself. "
            "Nothing is retried and no paid check runs on its own. "
            "The call limit holds within one process and resets on restart. "
            "Set a spending limit at the provider as well. You are responsible for what is sent and charged. "
            "Run it on localhost with a single worker and do not expose it to the public internet."
        )
    return f"""# {title}

[한국어](README.md)

This folder runs a setup evaluated in RAG Studio (v{seq}, config hash `{config_hash[:16]}`) as a search server, without
RAG Studio. It uses the same PipelineSpec (`spec.json`), the same engine (`rag_studio/`) and the same index (`index/`),
so it returns the same ranking as Studio.

## Run (Python 3.12)

With uv:

```
uv sync
{"uv run python prepare_models.py" if cross else ""}
uv run uvicorn server:app --port 8000
```

With pip only (Windows PowerShell):

```
python -m venv .venv
.venv\\Scripts\\python -m pip install -r requirements.txt
{".venv/Scripts/python.exe prepare_models.py" if cross else ""}
.venv\\Scripts\\python -m uvicorn server:app --port 8000
```

On macOS and Linux use `.venv/bin/python`.
Docker: `docker build -t {x.name.lower()} .`, then `docker run -p 127.0.0.1:8000:8000 {x.name.lower()}`.

The server has no sign-in, so it accepts only requests sent to this computer (127.0.0.1 or localhost).
To open it to other computers, put a proxy with sign-in in front and list its name in `RS_EXPORT_ALLOWED_HOSTS`,
separated by commas.

## Use

- `GET /health`: status and config hash
- `POST /query`: `{{"question": "..."}}` returns the search results (rank, chunk ID, score, metadata{
        ", chunk text" if include_text else ""
    })
- Optional framework bridge: install langchain-core==1.9.2 and langgraph==1.2.25 in a separate environment, then use
  `from server import langchain_retriever, langgraph_search` in Python.
  `langchain_retriever().invoke("question")` returns a list of Document objects, and
  `langgraph_search().invoke({{"question": "question"}})` returns the results and the state of the evidence.
  Paid generation never runs on its own. Keep external tracing and callbacks off and use a separate environment.

## Use from Python and the command line

```python
from rag import Rag

rag = Rag()
rag.search("question", top_k=5)["results"]   # rank, chunk ID, score, place in the source
rag.answer("question")                        # answer, citations, abstained
```

```
python rag.py search "question" --top-k 5
python rag.py answer "question" --json
python rag.py info
python rag.py verify
```

Run these in this folder (from code in another folder, add this folder to `sys.path`). They use the same index and code
as HTTP and MCP, and `--history "earlier question"` passes the conversation. External LLM answers run only on the HTTP
server. A setup that uses an embedding model downloads the model file from huggingface.co on the first run and works
offline after that. Your questions and sources are not sent. An empty question or a broken package is an error (exit
code 1). When the evidence is not enough, `answer` returns `abstained: true` and `answer: null`.
`verify` compares ranks, places in the source, answers and citations with `fixtures/expected.json` and exits with code 1
if anything differs. The messages that the commands print, and the reason for an abstention, are in Korean; the field
names in `--json` output are in English.

## Use as an MCP server (Claude Code, Cursor, Claude Desktop)

The package includes a local stdio MCP server, `mcp_server.py`, so an AI agent can call search and evidence-based
answers as tools. The official Python `mcp` package (MIT) is optional and is not part of the default install.

With uv (one command, nothing to install first):

```
uv run --with mcp python mcp_server.py
```

With pip only:

```
python -m pip install -r requirements-mcp.txt
python mcp_server.py
```

Paste `mcp.config.example.json` into the MCP settings of Claude Desktop, Claude Code (`.mcp.json`) or Cursor
(`.cursor/mcp.json`), and replace `/ABSOLUTE/PATH/TO/{x.name}` with the absolute path of this folder.

Claude Code CLI:

```
claude mcp add {x.name} -- uv run --with mcp --directory /absolute/path/to/{x.name} python mcp_server.py
```

Tools:
- `search_knowledge(query, top_k=5)`: ranking with document, revision, page and character range
- `answer_question(query)`: returns `answer`, `citations` and `abstained`. It abstains when the evidence is not enough
  or the package holds only the index.
- `package_info()`: config hash, manifest hash, search mode and number of documents (no secrets or API keys)

By default the server speaks standard input and output only, sends nothing out and only reads the index. MCP tools never
call an external (paid) LLM. For such a setup, use the HTTP server with owner authentication.
Without the `mcp` package, the server prints how to install it and stops.

## What is inside and what is not

- MCP server: `mcp_server.py` (stdio), `mcp.config.example.json`, `requirements-mcp.txt` (optional dependency mcp, MIT)
- Agent skill: `skills/<name>/SKILL.md` (name and description front matter plus run steps) and the plugin contract
  `plugin.json` (contract version, export version, entry points, declared permissions, SHA256 of every file). Studio's
  verification checks this contract strictly.
- Data: {
        "Chunk text is included, with your consent. The original files are not."
        if include_text
        else "index only. Chunk text and the original files are not included."
    }
- API keys and secrets are not included. The file list, hashes, dependency licenses and models are in `manifest.json`.
- `fixtures/expected.json`: the ranking, places in the source and answers that Studio gave for the same questions, used
  to check this package. It holds up to 10 reviewed questions from your dataset, never final test questions.
- The names of your source files are included to show where evidence came from. Check that they reveal nothing private.
- Reranking model files are not distributed. If this setup needs one, prepare_models.py downloads the pinned revision
  and checks the file hashes.
- {answer_note}
- Search and answers both return the place in the source (document, revision, page, character range). Whether an
  external answer is correct, and what it costs, is not checked.
"""
