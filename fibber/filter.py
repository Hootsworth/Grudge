from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Dict, List, Optional

from fibber.collect import (
    CandidateStory,
    compute_title_similarity,
    is_title_in_used,
    load_used_history,
    title_token_signature,
)

logger = logging.getLogger(__name__)

DEFAULT_ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")
MAX_HEADLINE_LENGTH = 110
# The prompt asks the model to copy original_title verbatim from a
# candidate, so a grounded story should match its candidate almost
# exactly. 0.75 leaves room for punctuation/truncation drift while
# rejecting stories recalled from memory that were never collected.
ORIGINAL_TITLE_MATCH_THRESHOLD = 0.75
# Final rewritten headlines are checked against used history with the
# same similarity threshold collect.py applies to candidate titles.
USED_HEADLINE_SIMILARITY_THRESHOLD = 0.65


FILTER_SYSTEM_PROMPT = """You are the lead editor for "Fibber", a daily comedy news game.
Your task is to review candidate weird news stories, select the top 9 funniest and most surprising stories, and rewrite them into crisp, neutral headlines.

CRITICAL SAFETY & CONTENT RULES:
- REJECT any story involving human death, injury, violence against people, murder, suicide, war, or physical harm.
- REJECT any story involving children, minors, or sexual content/crimes.
- REJECT stories identifying private individuals in embarrassing legal trouble unless it is world-famous absurd folklore (e.g. Florida man alligator drive-thru). Never mock private victims.
- PREFER absurd, harmless, whimsical, bizarre, or bureaucratic oddities (e.g. animals with jobs, food heists, bizarre ordinances, accidental deliveries, weird festivals).

REWRITE RULES:
- Rewrite each chosen story's headline in OUR OWN WORDS. NEVER copy the original headline text.
- Tone: Neutral, matter-of-fact, deadpan comedy.
- Length: STRICTLY under 110 characters. (Aim for 50-95 characters).
- Credit line ("s"): Write a concise one-line credit specifying the location, year/date, and outlet or context (e.g., "Lake City, Florida, 2016. Widely reported." or "Edinburgh Zoo, 2023. UPI Odd News.").

GROUNDING RULES:
- Select ONLY from the candidate stories provided. NEVER substitute a story from memory, however famous.
- "original_title" MUST be copied verbatim, character for character, from the chosen candidate's title.

OUTPUT FORMAT:
Return ONLY a valid JSON array containing exactly 9 objects. No markdown formatting, no commentary:
[
  {
    "original_title": "Original headline string",
    "t": "Rewritten headline under 110 characters",
    "s": "Location, Year. Outlet/Context."
  },
  ...
]"""


from fibber.ai import generate_completion, clean_json_response, resolve_provider_and_key


def assert_stories_grounded(
    stories: List[Dict[str, Any]],
    candidates: List[CandidateStory],
    used_history: Optional[List[Dict[str, Any]]] = None,
) -> None:
    """Reject AI-filter output that is not grounded in the candidates.

    Dedup in collect.py only sees candidate titles before the AI
    rewrite, so without this guard the model can drift off the
    candidate list, recall famous weird stories from memory, invent a
    credit line, and repeat earlier days' headlines straight into a
    review issue. Raising here fails generation loudly, and main()
    deploys the rotating backlog fallback instead of opening a bad
    review issue (same shape as the no-mock guard below).

    A story is grounded only if its original_title matches a collected
    candidate (exact normalized match, containment, or similarity >=
    ORIGINAL_TITLE_MATCH_THRESHOLD), no candidate is used twice, and
    its final rewritten headline is not too similar to a headline in
    used_history (used.json plus recent archive headlines, as passed
    by the caller).
    """
    if used_history is None:
        used_history = load_used_history()

    candidate_sigs = [title_token_signature(c.title) for c in candidates]
    matched_candidates: set = set()
    problems: List[str] = []

    for story in stories:
        original_title = (story.get("original_title") or "").strip()
        headline = (story.get("t") or "").strip()

        best_idx: Optional[int] = None
        best_similarity = 0.0
        original_sig = title_token_signature(original_title)
        if original_sig:
            for idx, cand_sig in enumerate(candidate_sigs):
                if not cand_sig:
                    continue
                if original_sig == cand_sig or original_sig in cand_sig or cand_sig in original_sig:
                    similarity = 1.0
                else:
                    similarity = compute_title_similarity(original_title, candidates[idx].title)
                if similarity > best_similarity:
                    best_similarity = similarity
                    best_idx = idx

        if best_idx is None or best_similarity < ORIGINAL_TITLE_MATCH_THRESHOLD:
            problems.append(
                f"original_title {original_title!r} does not match any collected "
                f"candidate (best similarity {best_similarity:.2f} < "
                f"{ORIGINAL_TITLE_MATCH_THRESHOLD})"
            )
        elif best_idx in matched_candidates:
            problems.append(
                f"candidate {candidates[best_idx].title!r} was selected more than once"
            )
        else:
            matched_candidates.add(best_idx)

        if headline and is_title_in_used(
            headline, used_history, threshold=USED_HEADLINE_SIMILARITY_THRESHOLD
        ):
            problems.append(
                f"headline {headline!r} is too similar to a previously used headline"
            )

    if problems:
        raise RuntimeError(
            "Post-filter guard rejected AI-filtered stories: " + "; ".join(problems)
        )


def call_anthropic_filter(
    candidates: List[CandidateStory],
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    used_history: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Send candidates to configured AI API (Gemini, OpenAI, Anthropic, Meta) to select and rewrite 9 stories."""
    # Format candidates list for prompt
    candidates_data = [
        {
            "index": idx + 1,
            "title": c.title,
            "source": c.source,
            "published_at": c.published_at,
            "summary": c.summary,
        }
        for idx, c in enumerate(candidates[:60])
    ]

    user_prompt = (
        f"Review these {len(candidates_data)} candidate news stories.\n"
        "Select the 9 funniest, safest, and most absurd stories. Rewrite each into a neutral headline "
        "(STRICTLY under 110 characters) and provide the 's' credit line.\n\n"
        f"Candidate Stories:\n{json.dumps(candidates_data, indent=2)}\n\n"
        "Return the 9 selected stories as a JSON array matching the specified format."
    )

    content_text = generate_completion(
        system_prompt=FILTER_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        temperature=0.3,
        max_tokens=2048,
        model=model,
        api_key=api_key,
    )

    cleaned_json = clean_json_response(content_text)

    parsed = json.loads(cleaned_json)
    if not isinstance(parsed, list):
        raise ValueError("Model did not return a JSON array.")

    results: List[Dict[str, Any]] = []
    for item in parsed:
        t = item.get("t", "").strip()
        s = item.get("s", "").strip()
        if len(t) > MAX_HEADLINE_LENGTH:
            # Enforce max length safely
            t = t[:MAX_HEADLINE_LENGTH].rsplit(" ", 1)[0].rstrip(",.- ")
        results.append(
            {
                "t": t,
                "real": True,
                "s": s,
                "original_title": (item.get("original_title") or "").strip(),
            }
        )

    if len(results) < 9:
        raise ValueError(f"Model returned only {len(results)} stories, needed at least 9.")

    selected = results[:9]
    # Post-filter guard: every story must trace back to a candidate the
    # model was actually shown (candidates[:60] above) and must not
    # repeat a previously used headline. Raises on any violation.
    assert_stories_grounded(selected, candidates[:60], used_history=used_history)
    for story in selected:
        story.pop("original_title", None)

    return selected


def get_mock_filtered_stories() -> List[Dict[str, Any]]:
    """Return 9 pre-filtered real stories for dry-run and offline tests."""
    return [
        {
            "t": "Florida man hurls a live alligator through a Wendy’s drive-thru window",
            "real": True,
            "s": "Lake City, Florida, 2016. Widely reported.",
        },
        {
            "t": "Australia sends soldiers with machine guns to fight emus, and loses",
            "real": True,
            "s": "The Great Emu War, Western Australia, 1932.",
        },
        {
            "t": "A Minnesota town elects a dog as its mayor",
            "real": True,
            "s": "Cormorant, Minnesota elected Duke the dog in 2014.",
        },
        {
            "t": "A penguin is knighted by the Norwegian King’s Guard",
            "real": True,
            "s": "Sir Nils Olav, Edinburgh Zoo’s king penguin, holds rank of brigadier.",
        },
        {
            "t": "Thieves steal millions of dollars of maple syrup from a Quebec reserve",
            "real": True,
            "s": "The Great Canadian Maple Syrup Heist, 2011 to 2012.",
        },
        {
            "t": "A laughter epidemic closes schools across a region of Tanzania",
            "real": True,
            "s": "The 1962 Tanganyika laughter epidemic.",
        },
        {
            "t": "Alaska town keeps a cat as honorary mayor for two decades",
            "real": True,
            "s": "Stubbs of Talkeetna, Alaska.",
        },
        {
            "t": "A 130-tonne fatberg clogs a London sewer, and gets put in a museum",
            "real": True,
            "s": "Whitechapel, 2017. A chunk went to the Museum of London.",
        },
        {
            "t": "Hundreds of people dance for days in a French city and cannot stop",
            "real": True,
            "s": "The Dancing Plague of 1518, Strasbourg.",
        },
    ]


def filter_and_rewrite_stories(
    candidates: List[CandidateStory],
    dry_run: bool = False,
    api_key: Optional[str] = None,
    model: str = DEFAULT_ANTHROPIC_MODEL,
    used_history: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Filter candidates and return 9 rewritten real stories."""
    has_key = bool(
        api_key
        or os.getenv("AI_API_KEY")
        or os.getenv("GEMINI_API_KEY")
        or os.getenv("GOOGLE_API_KEY")
        or os.getenv("OPENAI_API_KEY")
        or os.getenv("ANTHROPIC_API_KEY")
        or os.getenv("META_API_KEY")
        or os.getenv("GROQ_API_KEY")
    )
    if dry_run:
        logger.info("Using mock/fixture filtered stories (dry-run).")
        return get_mock_filtered_stories()
    if not has_key:
        raise RuntimeError(
            "No AI API key set; refusing to publish mock/fixture stories outside dry-run."
        )
    # No silent fixture fallback: if the AI filter fails, generation must
    # fail loudly so the rotating backlog fallback serves a fresh puzzle
    # instead of repeating the mock set.
    return call_anthropic_filter(
        candidates, api_key=api_key, model=model, used_history=used_history
    )
