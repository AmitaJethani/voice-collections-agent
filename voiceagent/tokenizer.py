"""Approximate token counter used for the cost lever comparison.

No tokenizer package (tiktoken etc.) is installed in this sandbox, so token
counts are estimated by a regex word/punctuation splitter and then converted
with a fixed ratio of 1.3 pieces per token. The ABSOLUTE numbers are therefore
an approximation; the BEFORE/AFTER comparison between the same code path with
and without the template lever is a like-for-like measurement of our own
prompt/completion text.
"""
from __future__ import annotations

import re

_PIECE_RE = re.compile(r"[A-Za-z]+|[0-9]+|[\u0600-\u06FF]+|[^\sA-Za-z0-9\u0600-\u06FF]")

# Approximate ratio from word/punctuation pieces to BPE tokens for mixed
# English/Arabic chat text. Applied uniformly to every call in the comparison.
PIECES_PER_TOKEN = 1.3


def count_tokens(text: str) -> int:
    if not text:
        return 0
    pieces = _PIECE_RE.findall(text)
    return max(1, int(round(len(pieces) * PIECES_PER_TOKEN)))
