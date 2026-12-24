"""BM25 Okapi(rag_runtime, 자체 구현).

score(q, d) = Σ_t idf(t) · tf·(k1+1) / (tf + k1·(1 − b + b·|d|/avgdl))
idf(t) = ln((N − df + 0.5)/(df + 0.5) + 1)   ← 음수가 나오지 않는 Lucene 방식
동점은 문서 순서(색인에 넣은 순서)로 결정해 같은 입력이면 같은 순위.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

from .tokenize import Tokenizer, get_tokenizer


@dataclass
class BM25Index:
    tokenizer_name: str
    tokenizer_version: str
    k1: float = 1.2
    b: float = 0.75
    doc_ids: list[str] = field(default_factory=list)
    doc_len: list[int] = field(default_factory=list)
    postings: dict[str, dict[int, int]] = field(default_factory=dict)

    @classmethod
    def build(
        cls, ids: Sequence[str], texts: Sequence[str], tokenizer: Tokenizer, k1: float = 1.2, b: float = 0.75
    ) -> BM25Index:
        if len(ids) != len(texts):
            raise ValueError("ids와 texts 길이가 달라요")
        if len(set(ids)) != len(ids):
            raise ValueError("문서 ID가 중복됐어요")
        idx = cls(tokenizer.name, tokenizer.version, k1, b)
        for i, (doc_id, text) in enumerate(zip(ids, texts, strict=True)):
            toks = tokenizer(text)
            idx.doc_ids.append(doc_id)
            idx.doc_len.append(len(toks))
            for t, n in Counter(toks).items():
                idx.postings.setdefault(t, {})[i] = n
        return idx

    @property
    def n(self) -> int:
        return len(self.doc_ids)

    @property
    def avgdl(self) -> float:
        return (sum(self.doc_len) / self.n) if self.n else 0.0

    def idf(self, term: str) -> float:
        df = len(self.postings.get(term, {}))
        return math.log((self.n - df + 0.5) / (df + 0.5) + 1)

    def scores(self, query: str, tokenizer: Tokenizer | None = None) -> dict[int, float]:
        tok = tokenizer or get_tokenizer(self.tokenizer_name)
        if tok.name != self.tokenizer_name:
            raise ValueError(f"색인 토크나이저({self.tokenizer_name})와 질의 토크나이저({tok.name})가 달라요")
        avg = self.avgdl or 1.0
        out: dict[int, float] = {}
        for t in dict.fromkeys(tok(query)):  # 더하는 순서가 실행마다 달라지면 끝자리가 달라져 동점이 뒤집힌다
            post = self.postings.get(t)
            if not post:
                continue
            idf = self.idf(t)
            for i, tf in post.items():
                denom = tf + self.k1 * (1 - self.b + self.b * self.doc_len[i] / avg)
                out[i] = out.get(i, 0.0) + idf * tf * (self.k1 + 1) / denom
        return out

    def search(
        self, query: str, k: int = 10, tokenizer: Tokenizer | None = None, allowed: set[str] | None = None
    ) -> list[tuple[str, float]]:
        sc = self.scores(query, tokenizer)
        items = [(i, s) for i, s in sc.items() if allowed is None or self.doc_ids[i] in allowed]
        items.sort(key=lambda x: (-x[1], x[0]))
        return [(self.doc_ids[i], s) for i, s in items[:k]]

    # ------------------------------------------------------------ 저장
    def to_json(self) -> str:
        return json.dumps(
            {
                "v": 1,
                "tokenizer": self.tokenizer_name,
                "tokenizer_version": self.tokenizer_version,
                "k1": self.k1,
                "b": self.b,
                "doc_ids": self.doc_ids,
                "doc_len": self.doc_len,
                "postings": {t: {str(i): n for i, n in p.items()} for t, p in self.postings.items()},
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, s: str) -> BM25Index:
        d = json.loads(s)
        idx = cls(d["tokenizer"], d["tokenizer_version"], d["k1"], d["b"], d["doc_ids"], d["doc_len"])
        idx.postings = {t: {int(i): n for i, n in p.items()} for t, p in d["postings"].items()}
        return idx
