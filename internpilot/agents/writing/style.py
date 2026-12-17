"""Step 8 of the writing pipeline: natural, human-sounding prose.

An original implementation of the principles in the HumanWriting plugin the owner uses with Codex
(openai-curated-remote/humanwriting 1.0.0, CC BY-SA 4.0, whose checklist adapts Wikipedia's "Signs of AI writing").
Only the ideas are used; no text is copied, so this file carries the project's own license. Principles kept:

* Build from meaning: concrete facts first, the real point early, each sentence with a job.
* Plain, exact verbs ("used", "built", "is") over elaborate substitutes ("utilized", "serves as").
* Sentence length follows the thought; openings vary; useful repetition of the right technical term is fine.
* Cut inflated significance, promotional gloss, "-ing" tails that manufacture importance, decorative triads and
  "not only X but also Y" frames, chatbot residue and throat-clearing, and summaries that restate the answer.
* Protect substance: names, numbers, units, qualifiers and technical terms are never traded for style.
* Never fake humanity (no invented anecdotes, typos or slang) and never claim the text was written without AI.

`issues()` finds patterns, `polish()` fixes only the mechanical ones (it never touches a number, name or claim),
`naturalness()` scores a draft, and `guidance()` is the instruction block given to the model.
"""
from __future__ import annotations

import re
import statistics

# Words that are fine alone but signal formulaic writing in clusters (diagnostic, not banned).
AI_VOCAB = ("additionally", "align", "aligns", "bolster", "crucial", "delve", "enduring", "enhance", "foster",
            "garner", "highlight", "interplay", "intricate", "landscape", "meticulous", "pivotal", "robust",
            "showcase", "showcasing", "tapestry", "testament", "underscore", "underscores", "vibrant", "seamless",
            "seamlessly", "synergy", "spearheaded", "leverage", "leveraging", "cutting-edge", "passionate",
            "thrilled", "invaluable", "dynamic", "holistic", "furthermore", "moreover", "realm", "embark",
            "unwavering", "transformative", "game-changing", "innovative", "deeply", "truly", "incredibly")
# Phrases that are almost always filler in an application answer.
CLICHES = ("i am excited to", "i'm excited to", "i am thrilled", "aligns perfectly", "perfect fit", "great fit",
           "i believe i would be", "i am confident that", "i'm confident that", "in today's", "fast-paced",
           "rapidly evolving", "ever-changing", "make a difference", "make an impact", "hit the ground running",
           "team player", "think outside the box", "wear many hats", "at the end of the day", "it is worth noting",
           "it's worth noting", "plays a crucial role", "plays a key role", "a testament to", "in conclusion",
           "to sum up", "all in all", "as an ai", "i hope this", "thank you for considering", "dream company",
           "unique opportunity", "invaluable experience", "valuable experience", "deeply passionate",
           "passion for", "i have always been", "ever since i was", "from a young age", "eager to learn",
           "a strong foundation", "solid foundation", "well-rounded", "proven track record", "excellent fit")
_ELABORATE = {r"\butili[sz](e|es|ed|ing)\b": "us\\1", r"\bserves as\b": "is", r"\bserved as\b": "was",
              r"\bstands as\b": "is", r"\bin order to\b": "to", r"\bprior to\b": "before",
              r"\bcommence(d)?\b": "start\\1", r"\bendeavou?r(ed)? to\b": "tried to", r"\bfacilitate(d)?\b": "enable\\1",
              r"\bdue to the fact that\b": "because", r"\ba wide (range|variety) of\b": "many",
              r"\bwhich allowed me to\b": "so I could", r"\bthis allowed me to\b": "That let me"}
_OPENERS = re.compile(r"^(additionally|furthermore|moreover|overall|ultimately|in addition|notably|importantly|"
                      r"interestingly|indeed|certainly|of course)[, ]+", re.I)
_SIGNIFICANCE_TAIL = re.compile(r",\s*(highlighting|underscoring|showcasing|demonstrating|reflecting|"
                                r"symbolizing|emphasizing|illustrating|ensuring|fostering|cementing)\b[^.]*", re.I)
_NOT_ONLY = re.compile(r"\bnot only\b[^.]{0,80}\bbut (also)?\b|\bit'?s not (just )?(about )?\w+[^.]{0,40}, it'?s\b",
                       re.I)
_TRIAD_ADJ = re.compile(r"\b(\w+(?:ive|al|ful|ous|ic|ent|ant|ible|able)), (\w+(?:ive|al|ful|ous|ic|ent|ant|ible|"
                        r"able)),? and (\w+(?:ive|al|ful|ous|ic|ent|ant|ible|able))\b", re.I)
_RESIDUE = re.compile(r"^(sure|certainly|of course|here is|here's|great question)\b|as an ai|"
                      r"i hope (this|that) helps|let me know|feel free to", re.I)
_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"'(])")


def sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENT.split(" ".join((text or "").split())) if s.strip()]


def issues(text: str, *, bullets: bool = False) -> list[str]:
    """Formulaic patterns in a draft, as short reasons (used for the repair prompt and the score)."""
    found: list[str] = []
    low = text.lower()
    for c in CLICHES:
        if c in low:
            found.append(f"cliché: '{c}'")
    vocab = [w for w in AI_VOCAB if re.search(rf"\b{re.escape(w)}\b", low)]
    if len(vocab) >= 2:
        found.append("formulaic vocabulary: " + ", ".join(vocab[:4]))
    if "—" in text or " -- " in text:
        found.append("em dash")
    if _SIGNIFICANCE_TAIL.search(text):
        found.append("an '-ing' tail that claims significance")
    if _NOT_ONLY.search(text):
        found.append("'not only ... but' frame")
    if _TRIAD_ADJ.search(text):
        found.append("three stacked adjectives")
    if _RESIDUE.search(text.strip()):
        found.append("chatbot residue")
    if not bullets:
        sents = sentences(text)
        opens = [" ".join(s.split()[:2]).lower() for s in sents]
        repeats = [o for o in set(opens) if opens.count(o) >= 2 and o not in {"i built", "i used"}]
        if repeats:
            found.append("repeated sentence openings: " + "; ".join(sorted(repeats)[:2]))
        starts_i = sum(s.split()[0] in {"I", "I'm", "I've", "My"} for s in sents if s.split())
        if len(sents) >= 4 and starts_i / len(sents) > .6:
            found.append("most sentences start with I or My")
        lengths = [len(s.split()) for s in sents]
        if len(lengths) >= 4 and statistics.pstdev(lengths) < 3:
            found.append("uniform sentence length")
        if any(n > 45 for n in lengths):
            found.append("a sentence over 45 words")
        if len(sents) >= 3 and re.match(r"^(overall|in short|in summary|ultimately|all of this|these experiences)",
                                        sents[-1], re.I):
            found.append("a closing summary that restates the answer")
    if re.search(r"^\s*(#|\*\*)", text, re.M):
        found.append("markdown formatting")
    return found


def polish(text: str, *, bullets: bool = False) -> str:
    """Mechanical fixes only. Never changes a number, a name, a technical term or the meaning of a claim."""
    out = text.replace("**", "").replace("—", ", ").replace(" -- ", ", ")
    for rx, rep in _ELABORATE.items():
        out = re.sub(rx, rep, out, flags=re.I)
    lines = out.split("\n") if bullets else [out]
    fixed = []
    for line in lines:
        prefix = "- " if bullets and line.lstrip().startswith(("-", "•", "*")) else ""
        body = re.sub(r"^\s*[-•*]\s*", "", line) if prefix else line
        parts = []
        for s in sentences(body):
            s = _OPENERS.sub("", s)
            s = s[:1].upper() + s[1:]
            parts.append(s)
        fixed.append(prefix + " ".join(parts))
    out = "\n".join(fixed)
    out = re.sub(r"\s+,", ",", out)
    out = re.sub(r",\s*,", ",", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out.strip()


def naturalness(text: str, *, bullets: bool = False) -> float:
    """1.0 for a draft with no formulaic patterns; each pattern costs a share."""
    return max(0.0, 1.0 - 0.2 * len(issues(text, bullets=bullets)))


def guidance(voice: str = "", tone: str = "", avoid: list[str] | None = None, samples: list[str] | None = None) -> str:
    """Writing instructions for the model. Original wording of the principles above."""
    lines = [
        "How to write it:",
        f"- Voice: {voice or 'an engineering student writing to an engineer they respect'}. "
        f"Tone: {tone or 'plain, specific, confident and professional, first person'}.",
        "- Put the strongest relevant result in the first sentence. Say what you built or changed, how, and what "
        "it did, with the exact numbers from the evidence. Let the reader judge the significance; do not announce it.",
        "- Use plain, exact verbs (built, measured, wrote, cut, designed, debugged) and the precise technical terms "
        "from the evidence. Keep a term once chosen; do not swap in synonyms for variety.",
        "- Let sentence length follow the thought: mix one short sentence with longer ones. Do not start two "
        "sentences the same way, and do not start most sentences with 'I'.",
        "- Show what you personally did. Keep the evidence's actor and scope: 'helped' stays 'helped', a team "
        "result stays a team result.",
        "- Connect your work to the employer's problems in their own words, only where the connection is real.",
        "- Leave out: greetings, restating the question, a closing summary, buzzwords and clichés "
        "('passionate', 'excited to', 'leverage', 'cutting-edge', 'fast-paced', 'perfect fit', 'team player'), "
        "stacked adjectives, 'not only ... but also' frames, '-ing' phrases that claim importance "
        "('highlighting', 'showcasing', 'underscoring'), em dashes, markdown and emojis.",
        "- Do not invent anecdotes, feelings, quotes or details to sound personal.",
    ]
    if avoid:
        lines.append("- Never use these phrases: " + "; ".join(f"'{a}'" for a in avoid if a.strip()) + ".")
    for s in [s.strip() for s in (samples or []) if s and s.strip()][:2]:
        lines.append(f"<writing_sample>{s[:1200].replace('<', '‹')}</writing_sample>")
    if samples:
        lines.append("- Match the rhythm and word choice of the writing samples. Take no facts from them.")
    return "\n".join(lines)
