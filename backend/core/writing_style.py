"""Apply the humanizer skill to writing tasks without being asked.

When a turn asks for prose (an email, a post, docs, marketing copy) or asks
to edit a draft, Asrār loads ``skills/humanizer/SKILL.md`` into that turn so
the text reads like a person wrote it. Coding, shell and ordinary chat turns
are left alone. Detection is a few regular expressions over the start of the
message: no model call and no file read unless the turn is a writing task.

The ``humanize_writing`` preference (Settings → Skills) turns this off.
"""

from __future__ import annotations

import re
from threading import Lock

SKILL_NAME = "humanizer"
_SCAN_CHARS = 1500

_LEAD = re.compile(
    r"^(?:(?:please|pls|hey|hi|ok(?:ay)?|so|now|then|also|quick(?:ly)?|"
    r"can you|could you|would you|will you|help me|i need you to|i want you to|"
    r"i(?:'d| would) like you to|asrar|asrār)[\s,!:]+)+"
)

# Verbs that make a piece of writing, or rework one.
_VERB = (
    r"(?:write|re-?write|draft|redraft|compose|craft|pen|edit|polish|proofread|copy-?edit|"
    r"revise|reword|rephrase|tighten(?: up)?|punch up|clean up|improve|humani[sz]e|"
    r"prepare|put together|come up with|create|make|give me|need|want|help with|help me with)"
)

# What gets written. "script" and "review" only count with a qualifier, since
# alone they usually mean code.
_PROSE = (
    r"(?:e-?mails?|newsletters?|(?:cover |sales |thank[- ]you |follow[- ]up |intro(?:duction)? )?letters?|"
    r"messages?|repl(?:y|ies)|dms?|texts?|sms|(?:thank[- ]you |sympathy |condolence |cover |welcome )(?:notes?|cards?)|"
    r"(?:blog |linkedin |social(?: media)? |facebook |instagram |launch |forum )?posts?|blogs?|articles?|essays?|op-?eds?|"
    r"press releases?|announcements?|bios?|biograph(?:y|ies)|about (?:us|page|section)|"
    r"landing pages?|(?:marketing |ad |sales |web(?:site)? |product |launch |email |social )?copy|copywriting|"
    r"taglines?|slogans?|headlines?|subject lines?|captions?|tweets?|threads?|ads?|adverts?|"
    r"product descriptions?|descriptions?|pitch(?:es)?|proposals?|reports?|memos?|briefs?|"
    r"speech(?:es)?|toasts?|eulog(?:y|ies)|stor(?:y|ies)|statements?|faqs?|readmes?|"
    r"documentation|docs|guides?|how-?tos?|tutorials?|release notes|changelogs?|case stud(?:y|ies)|"
    r"white ?papers?|brochures?|flyers?|invit(?:e|es|ation|ations)|outreach|cold emails?|"
    r"(?:video|podcast|youtube|sales|ad|radio) scripts?|"
    r"paragraphs?|intros?|introductions?|conclusions?|summar(?:y|ies)|"
    r"(?:product|book|restaurant|customer) reviews?|testimonial requests?|"
    r"wording|phrasing|prose|draft|text|this|it|the following|my writing)"
)

# What is code, not prose. The first noun after the verb decides, so
# "an email about the new function" is writing and "a function that sends
# an email" is not.
_CODE = (
    r"(?:functions?|methods?|class(?:es)?|scripts?|code|programs?|tests?|unit tests?|quer(?:y|ies)|"
    r"regex(?:es)?|regular expressions?|components?|endpoints?|modules?|librar(?:y|ies)|packages?|"
    r"docstrings?|commit messages?|commits?|migrations?|schemas?|configs?|configuration|dockerfiles?|"
    r"makefiles?|css|html|sql|json|yaml|toml|cli|bash|shell|python|javascript|typescript|java|rust|"
    r"golang|go code|c\+\+|kotlin|swift|php|ruby|react|vue|hooks?|types?|interfaces?|apps?|"
    r"applications?|bugs?|errors?|stack ?traces?|logs?|pull requests?|prs?|patch(?:es)?|diffs?|"
    r"files?\s+\S+\.(?:py|js|jsx|ts|tsx|rs|go|java|c|cpp|h|rb|php|sh))"
)

_NOUN = re.compile(rf"(?<![\w-])(?:(?P<code>{_CODE})|(?P<prose>{_PROSE}))(?![\w-])")
# A prose word used as a code qualifier: "a post endpoint", "the email field".
_CODE_AFTER = re.compile(
    r"\s+(?:endpoints?|fields?|models?|tables?|columns?|handlers?|queues?|apis?|routes?|components?|"
    r"schemas?|validat\w*|parsers?|buttons?|inputs?|forms?|types?|class(?:es)?|functions?|services?|"
    r"workers?|jobs?|selectors?|elements?|widgets?|modals?|views?|pages? component)(?![\w-])"
)
_VERB_AT = re.compile(rf"(?<![\w-]){_VERB}(?![\w-])")

# Requests that are about the writing itself, whatever the noun.
_DIRECT = re.compile(
    r"(?<![\w-])(?:humani[sz]e|de-?ai|sound(?:s|ing)? (?:more )?(?:human|natural|less (?:like )?(?:ai|a robot|robotic|corporate|stiff))|"
    r"less robotic|sounds? (?:like )?(?:ai|chatgpt|a robot|a bot)|ai[- ]sounding|ai writing (?:tells|patterns)|"
    r"marketing copy|ad copy|copywriting)(?![\w-])"
)
# Signs the message is code, used to keep "rewrite this" with pasted code out.
_CODE_TEXT = re.compile(r"```|^\s*(?:def|class|import|from|function|const|let|var|#include|public|SELECT)\b|[{};]\s*$",
                        re.MULTILINE)

_OBJECT_WORDS = 10


def is_writing_request(text: str) -> bool:
    """Does this message ask Asrār to write or edit prose for a reader?"""
    if not isinstance(text, str) or not text.strip():
        return False
    sample = text[:_SCAN_CHARS].lower()
    sample = re.sub(r"[‐‑‒–—]", "-", sample).replace("’", "'")
    head = _LEAD.sub("", sample.lstrip())
    first_line = head.split("\n", 1)[0]
    if _DIRECT.search(first_line):
        return True
    for verb in _VERB_AT.finditer(first_line):
        words = first_line[verb.end():].split()[:_OBJECT_WORDS]
        noun = _NOUN.search(" ".join(words))
        if not noun:
            continue
        if noun.group("code") or _CODE_AFTER.match(" ".join(words), noun.end()):
            return False
        word = noun.group("prose")
        if word in {"this", "it", "the following", "text", "draft"}:
            # "polish this:" with a pasted draft. "fix this" never gets here,
            # and pasted code means the request is about code.
            return not _CODE_TEXT.search(text[:_SCAN_CHARS])
        if verb.group(0) in {"make", "need", "want", "create", "give me"} and word in {
            "text", "reports", "report", "guides", "guide", "descriptions", "description",
            "summary", "summaries", "statements", "statement", "messages", "message",
        }:
            # "make a report of disk usage", "create a description field" are tasks, not prose.
            continue
        return True
    return False


def enabled() -> bool:
    try:
        from core.preferences import load_preferences
        return bool(getattr(load_preferences(), "humanize_writing", True))
    except Exception:
        return True


def applies(text: str) -> bool:
    """Writing turn and the preference is on. The preference is read only
    for writing turns, so other turns pay nothing."""
    return is_writing_request(text) and enabled()


INTRO = (
    "This turn asks for writing, so Asrār's humanizer skill is applied automatically. "
    "Write (or rewrite) the requested text so it reads like a person wrote it for this reader: "
    "follow the skill below while drafting, check the result against its patterns privately, "
    "and return the finished writing. Don't mention the skill or list the patterns unless the user asks."
)

COMPACT = (
    "This turn asks for writing. Write plainly for the reader: lead with the point; use concrete facts "
    "instead of praise; cut filler (\"in order to\", \"it's worth noting\"), stock openers (\"In today's "
    "fast-paced world\"), \"not just X, but Y\" contrasts, one-line morals, forced lists of three, chatbot "
    "greetings and sign-offs, decorative bold and emoji, and dashes used as all-purpose connectors. "
    "Keep every fact, quote, number and request; never invent quotes, statistics or testimonials. "
    "Load the humanizer skill with use_skill for the full guide."
)


def skill_text() -> str:
    from core import skills
    skill = skills.load_skill(SKILL_NAME)
    if not skill:
        return ""
    return re.sub(r"\A---\n.*?\n---\n", "", skill["content"], count=1, flags=re.DOTALL).strip()


def prompt_item(text: str, *, compact: bool = False, already: list[str] | None = None) -> dict | None:
    """The skill as an entry for the API runtime's system prompt, or None."""
    if already and SKILL_NAME in already:
        return None
    if not applies(text):
        return None
    if compact:
        return {"name": SKILL_NAME, "content": COMPACT, "auto": True}
    body = skill_text()
    if not body:
        return None
    return {"name": SKILL_NAME, "content": INTRO + "\n\n" + body, "auto": True}


# Subscription runtimes (Codex, Claude Code, Kimi, Muse) keep their own
# thread history, so the full guide goes in once per conversation and later
# writing turns get a short reminder.
_sent: set[str] = set()
_sent_lock = Lock()


def runtime_note(message: str, conversation_id: str | None) -> str:
    """Text to append to a subscription runtime's turn input; "" when none."""
    if not applies(message):
        return ""
    key = conversation_id or ""
    with _sent_lock:
        first = not key or key not in _sent
    if not first:
        return ("\n\n[Asrār: this is a writing task. Apply the humanizer skill given earlier in this "
                "conversation to the text you write. Don't mention it.]")
    body = skill_text()
    if not body:
        return ""
    if key:
        with _sent_lock:
            if len(_sent) > 5000:
                _sent.clear()
            _sent.add(key)
    return f"\n\n<asrar-skill name=\"{SKILL_NAME}\">\n{INTRO}\n\n{body}\n</asrar-skill>"
