"""Deterministic Chinese and compound tokens for the SQLite FTS index."""

from collections.abc import Iterator
import logging
import re
from threading import Lock
import unicodedata

import jieba

jieba.setLogLevel(logging.WARNING)


_HAN = re.compile(r"([\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U000323af]+)")
_COMPOUND = re.compile(r"[^\W_]+(?:[-_.+][^\W_]+)*[+#]*", re.UNICODE)
_COMPOUND_PART = re.compile(r"[^\W_]+", re.UNICODE)


def normalize_text(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().strip()


def is_single_han(text: str) -> bool:
    return len(text) == 1 and _HAN.fullmatch(text) is not None


def escape_fts5_token(token: str) -> str:
    return '"' + token.replace('"', '""') + '"'


class MemoryTokenizer:
    """One stable vocabulary for every library. Jieba initializes on first Chinese text."""

    def __init__(self):
        self._jieba = jieba.Tokenizer()
        self._lock = Lock()

    def index_text(self, text: str) -> str:
        with self._lock:
            return " ".join(self._tokens(text, index=True))

    def query_expression(self, text: str, *, broad: bool = False) -> str:
        with self._lock:
            terms = dict.fromkeys(self._tokens(text, index=broad))
        operator = " OR " if broad else " AND "
        return operator.join(escape_fts5_token(term) for term in terms)

    def _tokens(self, text: str, *, index: bool) -> Iterator[str]:
        for index_in_text, segment in enumerate(_HAN.split(normalize_text(text))):
            if index_in_text % 2:
                if index:
                    words = self._jieba.cut_for_search(segment, HMM=False)
                else:
                    words = self._jieba.cut(segment, HMM=False)
                yield from words
                if index:
                    yield from (segment[i:i + 2] for i in range(len(segment) - 1))
            else:
                for token in _COMPOUND.findall(segment):
                    yield token
                    if index:
                        yield from (part for part in _COMPOUND_PART.findall(token) if part != token)
