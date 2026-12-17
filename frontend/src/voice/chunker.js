// Streamed reply text → speakable chunks (mirrors backend/voice/text.py).
// The first chunk is cut at a clause once there are a few words, so speech
// starts while the model is still writing; later chunks are whole sentences.
// Markdown, code and links are never read out.

const SENTENCE_END = /[.!?…]["')\]]*(?=\s)/;
const CLAUSE_END = /[,;:—–](?=\s)/;
const FIRST_CLAUSE_WORDS = 4;
const MAX_CHUNK_CHARS = 220;

export function speakable(text) {
  return (text || "")
    .replace(/```[\s\S]*?(```|$)/g, " I've put the code in the chat. ")
    .replace(/\{\{secret:[^}]*\}\}/g, " ")
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/https?:\/\/\S+/g, " the link in the chat ")
    .replace(/`([^`]*)`/g, "$1")
    .replace(/(^|\s)[#>*\-+]+\s+|\*\*|__|~~|\|/gm, " ")
    .replace(/(^|\s)[*_](?=\S)|(?<=\S)[*_](?=\s|$)/g, "$1")
    .replace(/&/g, " and ")
    .replace(/\s+/g, " ")
    .trim();
}

const hasWords = text => /[\p{L}\p{N}]/u.test(text);

export class Chunker {
  constructor() { this.buffer = ""; this.spokenAny = false; }

  feed(token) { this.buffer += token; return this.drain(false); }

  flush() { return this.drain(true); }

  drain(final) {
    const chunks = [];
    for (;;) {
      let text = this.buffer;
      const fences = (text.match(/```/g) || []).length;
      if (fences % 2 === 1 && !final) text = text.slice(0, text.lastIndexOf("```"));
      let cut = this.cut(text);
      const fence = text.indexOf("```");
      if (fence >= 0 && !text.slice(0, fence).trim()) {
        // A whole code block comes first: take it in one piece.
        const close = text.indexOf("```", fence + 3);
        if (close >= 0) cut = close + 3;
      } else if (fence > 0 && (cut == null || cut > fence)) {
        cut = fence; // say what comes before a code block first
      }
      if (cut == null && text.length < this.buffer.length && hasWords(text)) cut = text.length; // a code block starts here
      if (cut == null) break;
      const piece = this.buffer.slice(0, cut);
      this.buffer = this.buffer.slice(cut);
      const spoken = speakable(piece);
      if (spoken && hasWords(spoken)) { chunks.push(spoken); this.spokenAny = true; }
    }
    if (final) {
      const spoken = speakable(this.buffer);
      this.buffer = "";
      if (spoken && hasWords(spoken)) chunks.push(spoken);
    }
    return chunks;
  }

  cut(text) {
    const sentence = SENTENCE_END.exec(text);
    if (!this.spokenAny) {
      const clause = CLAUSE_END.exec(text);
      if (clause && (!sentence || clause.index < sentence.index)
        && text.slice(0, clause.index).trim().split(/\s+/).length >= FIRST_CLAUSE_WORDS) {
        return clause.index + clause[0].length;
      }
    }
    if (sentence) return sentence.index + sentence[0].length;
    const para = text.indexOf("\n\n");
    if (para >= 0) return para + 2;
    if (text.length > MAX_CHUNK_CHARS) {
      const space = text.lastIndexOf(" ", MAX_CHUNK_CHARS);
      return space > 0 ? space : MAX_CHUNK_CHARS;
    }
    return null;
  }
}
