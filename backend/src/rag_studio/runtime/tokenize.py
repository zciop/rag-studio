"""BM25 토크나이저(rag_runtime). 이름·버전이 색인 메타에 들어가 바뀌면 재색인이 필요하다(ADR 0007)."""

from __future__ import annotations

import re
import threading
import unicodedata
from functools import lru_cache
from importlib.metadata import version
from typing import Any, Protocol

from .language import HAN, HANGUL, KANA, normalize_for_search

WORD = re.compile(r"[0-9A-Za-z가-힣]+")


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower()


class Tokenizer(Protocol):
    name: str
    version: str

    def __call__(self, text: str) -> list[str]: ...


class WhitespaceTokenizer:
    """공백 토큰(테스트·수기 계산용)."""

    name, version = "whitespace", "1"

    def __call__(self, text: str) -> list[str]:
        return _norm(text).split()


class BigramTokenizer:
    """문자 bigram: 설치 없이 한국어 조사 변형에도 어느 정도 강하다. 한 글자 단어는 그대로 둔다."""

    name, version = "char_bigram", "1"

    def __call__(self, text: str) -> list[str]:
        out: list[str] = []
        for w in WORD.findall(_norm(text)):
            if len(w) == 1 or w.isascii():
                out.append(w)
            else:
                out.extend(w[i : i + 2] for i in range(len(w) - 1))
        return out


KEEP_TAGS = ("NN", "NR", "NP", "VV", "VA", "XR", "SL", "SN", "SH", "MAG")


@lru_cache(maxsize=1)
def _kiwi():  # type: ignore[no-untyped-def]
    from kiwipiepy import Kiwi

    return Kiwi()


class KiwiTokenizer:
    """Kiwi 형태소: 명사·동사·형용사 어간·외국어·숫자만 남긴다(조사·어미 제거)."""

    name = "kiwi"

    def __init__(self) -> None:
        import kiwipiepy

        self.version = f"{kiwipiepy.__version__}:{','.join(KEEP_TAGS)}"

    def __call__(self, text: str) -> list[str]:
        toks: list[Any] = list(_kiwi().tokenize(_norm(text)))
        return [t.form for t in toks if t.tag.startswith(KEEP_TAGS)]


class Segmenter(Protocol):
    """띄어쓰기가 없는 문자 체계를 토큰으로 나누는 확장 지점. 버전이 색인 메타에 들어간다."""

    name: str
    version: str

    def __call__(self, run: str) -> list[str]: ...


class CjkBigramSegmenter:
    """일본어·중국어 기본 처리: 같은 문자 체계가 이어진 구간을 문자 bigram으로 나눈다(사전 없음)."""

    name, version = "cjk_bigram", "1"

    def __call__(self, run: str) -> list[str]:
        return [run] if len(run) == 1 else [run[i : i + 2] for i in range(len(run) - 1)]


# 일본어·중국어 형태소 분석기를 붙일 때 이 값만 바꾼다. 이름·버전이 달라지면 기존 색인은 다시 만들어야 한다.
CJK_SEGMENTER: Segmenter = CjkBigramSegmenter()
_CJK_RUN = re.compile(f"[{KANA}ー]+|[{HAN}]+")
_HANGUL = re.compile(f"[{HANGUL}]")
# 쉼표는 세 자리마다 찍은 것만 수의 일부로 본다. "2019,2020"은 수 두 개다.
NUMBER = r"(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)*"
_WORD_OR_NUMBER = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)*|" + NUMBER)
# 어간 추출기가 다루지 않는 영어 불규칙형. 자주 쓰는 것만 원형으로 모은다.
_IRREGULAR = {
    form: base
    for base, forms in {
        "be": "am is are was were been being",
        "become": "became",
        "begin": "began begun",
        "break": "broke broken",
        "bring": "brought",
        "build": "built",
        "buy": "bought",
        "choose": "chose chosen",
        "come": "came",
        "do": "does did done",
        "draw": "drew drawn",
        "fall": "fell fallen",
        "find": "found",
        "fight": "fought",
        "fly": "flew flown",
        "get": "got gotten",
        "give": "gave given",
        "go": "went gone",
        "grow": "grew grown",
        "have": "has had",
        "hold": "held",
        "keep": "kept",
        "know": "knew known",
        "lead": "led",
        "leave": "left",
        "lose": "lost",
        "make": "made",
        "pay": "paid",
        "rise": "rose risen",
        "run": "ran",
        "say": "said",
        "see": "saw seen",
        "sell": "sold",
        "send": "sent",
        "speak": "spoke spoken",
        "spend": "spent",
        "take": "took taken",
        "teach": "taught",
        "think": "thought",
        "win": "won",
        "write": "wrote written",
        "child": "children",
        "man": "men",
        "woman": "women",
        "person": "people",
    }.items()
    for form in forms.split()
}


_stemmers = threading.local()


def _english():  # type: ignore[no-untyped-def]
    """어간 추출기는 처리 중인 단어를 자기 안에 들고 있어 스레드마다 하나씩 쓴다."""
    import snowballstemmer

    if not hasattr(_stemmers, "english"):
        _stemmers.english = snowballstemmer.stemmer("english")
    return _stemmers.english


@lru_cache(maxsize=65536)
def stem_english(word: str) -> str:
    """영어 단어의 검색용 어간. ASCII 단어가 아니면 그대로 돌려준다."""
    if not word.isascii() or not word.replace("'", "").isalpha():
        return word
    base = word.removesuffix("'s").replace("'", "")
    return _english().stemWord(_IRREGULAR.get(base, base))


def _plain_words(text: str) -> list[str]:
    """단어는 어간으로, 숫자는 자릿수 쉼표를 뺀 값으로."""
    return [w.replace(",", "") if w[0].isdigit() else stem_english(w) for w in _WORD_OR_NUMBER.findall(text)]


class MultilingualTokenizer:
    """한국어는 Kiwi, 영어는 단어·어간, 일본어·중국어는 확장 분절기로 나눈다.

    한 문서에 여러 언어가 섞여도 문자 체계별로 처리한다. 검색용 정규화는 토큰에만 적용한다.
    """

    name = "multilingual"

    def __init__(self) -> None:
        import kiwipiepy

        self.version = (
            f"2;kiwi={kiwipiepy.__version__}:{','.join(KEEP_TAGS)};snowball={version('snowballstemmer')}"
            f";{CJK_SEGMENTER.name}={CJK_SEGMENTER.version}"
        )

    def __call__(self, text: str) -> list[str]:
        out: list[str] = []
        pos = 0
        norm = normalize_for_search(text)
        for m in _CJK_RUN.finditer(norm):
            out += self._words(norm[pos : m.start()])
            out += CJK_SEGMENTER(m.group())
            pos = m.end()
        return out + self._words(norm[pos:])

    def _words(self, text: str) -> list[str]:
        if not text.strip():
            return []
        if not _HANGUL.search(text):
            return _plain_words(text)
        out: list[str] = []
        tokens: list[Any] = list(_kiwi().tokenize(text))
        for t in tokens:
            if t.tag.startswith(("SL", "SN", "W_")):
                # Kiwi는 Q3-2025·전화번호·주소를 W_ 태그 한 덩어리로 묶는다. 버리지 않고 단어와 숫자로 나눈다.
                out += _plain_words(t.form)
            elif t.tag.startswith(KEEP_TAGS):
                out.append(t.form)
        return out


TOKENIZERS = ("kiwi", "char_bigram", "multilingual")


def get_tokenizer(name: str) -> Tokenizer:
    match name:
        case "multilingual":
            return MultilingualTokenizer()
        case "kiwi":
            return KiwiTokenizer()
        case "char_bigram":
            return BigramTokenizer()
        case "whitespace":
            return WhitespaceTokenizer()
    raise ValueError(f"알 수 없는 토크나이저: {name}")
