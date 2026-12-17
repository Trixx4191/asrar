"""Turn streamed reply text into speakable chunks.

The first chunk is cut early (at a clause boundary once there are a few words)
so the voice can start while the model is still writing; later chunks are whole
sentences, which sound more natural. Markdown, code and links are never read out.
"""
import re

_CODE_FENCE = re.compile(r"```.*?(```|$)", re.S)
_INLINE_CODE = re.compile(r"`([^`]*)`")
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_URL = re.compile(r"https?://\S+")
_SECRET = re.compile(r"\{\{secret:[^}]*\}\}")
_MARKS = re.compile(r"(^|\s)[#>*\-+]+\s+|\*\*|__|~~|(?<!\w)[*_](?!\s)|(?<!\s)[*_](?!\w)|\|", re.M)
_SPACES = re.compile(r"\s+")

SENTENCE_END = re.compile(r"[.!?…](?:[\"')\]]*)(?=\s)")
CLAUSE_END = re.compile(r"[,;:—–](?=\s)")
FIRST_CLAUSE_WORDS = 4
MAX_CHUNK_CHARS = 220


def speakable(text: str) -> str:
    """Markdown reply text -> plain words for TTS."""
    text = _CODE_FENCE.sub(" I've put the code in the chat. ", text or "")
    text = _SECRET.sub(" ", text)
    text = _LINK.sub(r"\1", text)
    text = _URL.sub(" the link in the chat ", text)
    text = _INLINE_CODE.sub(r"\1", text)
    text = _MARKS.sub(" ", text)
    text = text.replace("&", " and ")
    return _SPACES.sub(" ", text).strip()


class Chunker:
    """Feed streamed tokens, get back chunks ready to speak."""

    def __init__(self):
        self.buffer = ""
        self.spoken_any = False
        self.in_code = False

    def feed(self, token: str) -> list[str]:
        self.buffer += token
        return self._drain(final=False)

    def flush(self) -> list[str]:
        return self._drain(final=True)

    def _drain(self, final: bool) -> list[str]:
        chunks = []
        while True:
            # Hold back an unfinished code block: it is replaced by one sentence.
            fences = self.buffer.count("```")
            text = self.buffer
            if fences % 2 == 1 and not final:
                text = text[:text.rfind("```")]
            cut = self._cut(text)
            fence = text.find("```")
            if fence >= 0 and not text[:fence].strip():
                # A whole code block comes first: take it in one piece, so it
                # becomes a single "the code is in the chat" sentence.
                close = text.find("```", fence + 3)
                cut = close + 3 if close >= 0 else cut
            elif fence > 0 and (cut is None or cut > fence):
                cut = fence  # say what comes before a code block first
            if cut is None and len(text) < len(self.buffer) and re.search(r"\w", text):
                cut = len(text)  # an unfinished code block starts here
            if cut is None:
                break
            piece, self.buffer = self.buffer[:cut], self.buffer[cut:]
            spoken = speakable(piece)
            if spoken and re.search(r"\w", spoken):
                chunks.append(spoken)
                self.spoken_any = True
        if final:
            spoken = speakable(self.buffer)
            self.buffer = ""
            if spoken and re.search(r"\w", spoken):
                chunks.append(spoken)
        return chunks

    def _cut(self, text: str) -> int | None:
        match = SENTENCE_END.search(text)
        if not self.spoken_any:
            clause = CLAUSE_END.search(text)
            if clause and (match is None or clause.start() < match.start()):
                if len(text[:clause.start()].split()) >= FIRST_CLAUSE_WORDS:
                    return clause.end()
        if match:
            return match.end()
        if "\n\n" in text:
            return text.index("\n\n") + 2
        if len(text) > MAX_CHUNK_CHARS:
            space = text.rfind(" ", 0, MAX_CHUNK_CHARS)
            return space if space > 0 else MAX_CHUNK_CHARS
        return None
