# Where this skill comes from

`SKILL.md` is Humanizer by Siqi Chen ([blader/humanizer](https://github.com/blader/humanizer)), version 5.0.2, commit `772ddef05eaca885ea74a24eb3ff56c96a200a3b` (19 December 2026). It is used under the MIT License; see `LICENSE` in this folder. Humanizer itself draws on Wikipedia's [Signs of AI writing](https://en.wikipedia.org/wiki/Wikipedia:Signs_of_AI_writing), written by WikiProject AI Cleanup.

Asrār added the skill on 16 December 2026 from version 5.0.0 (commit `a7d8ee0`) and updated it to 5.0.2 on 26 December 2026. Only `SKILL.md` and `LICENSE` were copied. The plugin manifests, README, images and validation script stayed upstream.

## What Asrār changed

Patterns 1 to 26 and the editing instructions are upstream's text, unchanged apart from these additions:

| Change | Where it came from |
|---|---|
| The description names emails, posts, docs and marketing copy, so Asrār's model picks the skill for writing tasks. Version marked `5.0.2-asrar.1`. | Asrār |
| "What to protect" forbids invented quotations, testimonials, customer names, statistics and sources. Upstream already lets the skill add facts it knows are true. This rule keeps marketing copy from making up evidence. | [ZaynJarvis/ai-writing-humanizer](https://github.com/ZaynJarvis/ai-writing-humanizer) and [AIScientists-Dev/academic-humanizer](https://github.com/AIScientists-Dev/academic-humanizer) (MIT), both of which forbid invented evidence |
| §27 Filler phrases and buried verbs | Filler list: [Aboudjem/humanizer-skill](https://github.com/Aboudjem/humanizer-skill) (P18, P22) and [AnkitaSontakke/humanize-writing](https://github.com/AnkitaSontakke/humanize-writing). Nominalisations: ZaynJarvis/ai-writing-humanizer |
| §28 Generic praise instead of the fact | Wikipedia's Signs of AI writing (generic praise replacing a specific achievement); the "could this describe any product?" test from AnkitaSontakke/humanize-writing; named references from [NulightJens/humanizer-stack](https://github.com/NulightJens/humanizer-stack) (structural-humanizer audit 4) |
| §29 Stock openers and hooks | AnkitaSontakke/humanize-writing ("In today's fast-paced world", "I hope this email finds you well", "Whether you're a…"); Aboudjem/humanizer-skill (P39, P41, P53) |
| §30 Abstractions that act and imagined crowds | Aboudjem/humanizer-skill (P44 false agency, P45 detached generalisation) |
| §31 Template and tool leftovers | Wikipedia's Signs of AI writing (placeholders, editor notes, `utm_source=chatgpt.com`, Markdown in the wrong medium); Aboudjem/humanizer-skill (P28, P33–P35, P52, hygiene part only) |
| §32 The lesson repeated in every section | NulightJens/humanizer-stack (structural-humanizer audit 1) |

The new patterns' wording and examples are Asrār's own. Only ideas and short watched phrases were taken from the sources above, not their text. Only academic-humanizer's `SKILL.md` states a license (MIT).

## What was compared and left out

- **Detector-evasion techniques.** Aboudjem/humanizer-skill's "perplexity" rule (pick the less likely word), its detector-framed "burstiness" rule, inserted imperfections or errors, and per-model "fingerprint" avoidance in NulightJens/humanizer-stack. These aim at AI detectors rather than at the reader. Humanizer and Wikipedia's guide both say that beating detectors is not the goal.
- **Scores.** 0–100 "AI-tell" scores. A score rewards the wrong thing.
- **Narrow genres.** Academic and grant-proposal rules (academic-humanizer), Chinese-only rules (ai-writing-humanizer) and Wikipedia's citation and edit-summary tells.
- **Blanket bans.** Some forks strip every em dash or require contractions everywhere. Upstream's §8 and its voice rules handle those case by case, which is better.

## Updating

To take a newer upstream release, compare its `SKILL.md` with the commit above. Apply its changes here and keep section G and the extra "What to protect" line. Upstream uses serial commas ("A, B, and C") from 5.0.2 on, so Asrār's additions do too. If upstream adds a pattern, renumber section G so the numbers run without gaps.
