"""Research reports: Gemini plans the queries, Tavily searches, Gemini writes the report with its sources.

Every query goes through `auditclue.research.TavilySearch`, so the case-name firewall applies (no name, place or
number from the practice case can reach a query), results are cached under research/cache and each query is logged.
Reports are written to research/reports/<slug>.md. Usage:

    uv run python scripts/neon_research.py [--per-topic 6] [--model gemini-4-neon] [slug ...]
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from google import genai

from auditclue.config import load_settings
from auditclue.research import RESEARCH_DIR, SearchCapReached, TavilySearch, UnsafeQuery, load_case_terms

REPORTS = RESEARCH_DIR / "reports"
LOG = RESEARCH_DIR / "report_queries.jsonl"

CONTEXT = """We are a four-person team at a weekend hackathon (Berlin, November 2026) in the track "Audit Clue" by
Cortea, an AI audit startup: our tool finds the people who falsified a company's books in a synthetic ledger, requests
supporting documents with a stated reason, builds evidence chains, shows who is not to blame, and a human approves each
accusation with an SMS code; an AI agent operates the run while the human watches a browser board. Tomorrow we must
show a live demo, pitch, and cut a two-minute trailer of the app. We are restyling the board in an investigative,
document-and-stamp look. Partner prizes we enter: Gemini, ClickHouse, Vonage (2FA), Tavily, Aikido (security)."""

TOPICS = {
    "trailer-two-minutes": "How to make a two-minute product trailer of a web app in a few hours: structure and "
    "pacing that works for hackathon and startup demo videos, what judges remember, title cards and captions without "
    "voice-over, screen recording and cutting with free tools on Linux (ffmpeg, OBS, Kdenlive, Shotcut), export "
    "settings, common mistakes. Give a concrete shot list template and an ffmpeg-only fallback.",
    "investigative-ui-style": "Visual design references for an investigative / forensic / case-file interface that "
    "stays credible for auditors: document-centred layouts, evidence highlighting, rubber-stamp marks in pure CSS, "
    "serif plus mono typography with system fonts, ledger rules, colour palettes that survive a venue projector, "
    "contrast guidance (WCAG) for projected dark versus light themes, and what makes such a style look like a toy.",
    "hackathon-demo-and-pitch": "What wins a three-minute live demo and pitch at an AI hackathon: evidence from "
    "judges' write-ups and organisers' guides on structure, the first 20 seconds, live-demo failure handling, how to "
    "show an AI agent working with a human in the loop, how to present numbers honestly, and frequent reasons strong "
    "projects lose in the room.",
    "ai-audit-market-and-judges": "The AI audit and fraud-detection product landscape and what audit professionals "
    "say they need from AI tools: evidence traceability, sampling versus full-population testing, materiality, "
    "professional scepticism, documentation of audit evidence (ISA 230, ISA 240, ISA 500 in plain words), human "
    "sign-off; publicly available information on the startup Cortea (what it builds, how it describes its product, "
    "founders' public statements) so a pitch can speak their language. Public facts only.",
    "human-in-the-loop-agents": "Good practice and current thinking on AI agents that act with human approval: "
    "approval gates, two-factor confirmation for consequential actions, audit trails of agent actions, the Model "
    "Context Protocol (MCP) as a way to operate tools, 'agent operates, human decides' patterns in regulated work, "
    "and how to explain this convincingly in ninety seconds.",
    "sponsor-prize-angles": "For each of these developer-tool sponsors, what they publicly say they look for in "
    "hackathon projects and what a strong 15-second proof looks like: Google Gemini (model in the core path, "
    "multimodal document reading), ClickHouse and chDB (analytical SQL on large data, embedded use), Vonage Verify "
    "(2FA for consequential actions), Tavily (search for agents, grounding), Aikido Security (secure build, SAST, "
    "secrets, dependencies). Include past hackathon winners' write-ups where available.",
    "noir-interface-design": "Film noir and interrogation-room aesthetics translated into user interfaces: how "
    "designers build noir-styled websites, dashboards and game menus (chiaroscuro lighting, venetian-blind shadows, "
    "desk-lamp vignettes, typewriter and stencil type, case files, evidence boards, rubber stamps), CSS techniques "
    "for these effects without images (gradients, blend modes, text-shadow, SVG filters for ink and grain), how to "
    "keep documents legible inside a dark noir frame, and examples of detective-themed web design that work.",
    "inspection-desk-games-ui": "User-interface design of document-inspection and bureaucracy games and of "
    "detective deduction games as a GENRE (desk with papers, stamps for approve and deny, rulebook, discrepancy "
    "highlighting, case boards): design analyses and post-mortems explaining why the tactile desk metaphor is "
    "engaging, what interaction patterns make checking documents feel satisfying, and how to borrow the general "
    "idea for a serious tool without copying any specific game's art, layout or name.",
    "hardboiled-narration-and-trailers": "How hardboiled detective narration is written: voice, rhythm, similes, "
    "dry humour and understatement in classic noir prose and film voice-over, common tropes and how parody uses "
    "them, guidance on writing a short comedic noir monologue; how film-noir style trailers and title cards are "
    "built (pacing, black-and-white grading, title typography, music cues), and examples of tech or product videos "
    "that used a noir detective parody well.",
    "trailer-voice-and-sound": "Practical ways to add narration and sound to a short product trailer in a few "
    "hours with free or API tools: text-to-speech voices that suit a gravelly narrator (including Google Gemini "
    "text-to-speech), prompt and pacing tips for TTS, royalty-free noir jazz and rain ambience sources and their "
    "licences (CC0 / public domain), mixing narration under music with ffmpeg (ducking, loudness), subtitles burned "
    "in with ffmpeg, black-and-white film-grain grading with ffmpeg filters.",
    "deep-male-narrator-voices": "Choosing a deep male narrator voice for a film-noir style trailer with "
    "text-to-speech: which prebuilt voices of Google Gemini text-to-speech are male and low or gravelly (voice names "
    "and their described character), which stock voices the Gradium text-to-speech API offers (names, gender, "
    "language, voice ids, how to list the catalogue), how to prompt or configure TTS for a slow, dry, deadpan "
    "hardboiled detective delivery (style instructions, speed, pauses), and audio post-processing with ffmpeg "
    "to deepen and warm a voice without artefacts (pitch shift, EQ, compression).",
}


def _json_list(text: str) -> list[str]:
    match = re.search(r"\[.*\]", text or "", re.S)
    try:
        return [str(q).strip() for q in json.loads(match.group(0))] if match else []
    except (ValueError, AttributeError):
        return []


def _log(record: dict) -> None:
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def research(slug: str, brief: str, client: genai.Client, search: TavilySearch, model: str, per_topic: int) -> str:
    plan = client.models.generate_content(model=model, contents=(
        f"{CONTEXT}\n\nResearch topic: {brief}\n\nWrite {per_topic} web search queries (English, 4-12 words each, "
        "generic: no personal names of private people, no numbers) that together cover the topic from different "
        "angles. Answer with a JSON array of strings and nothing else."))
    queries = _json_list(plan.text)[:per_topic]
    found, used = [], []
    for query in queries:
        try:
            results = search.search(query)
        except UnsafeQuery as exc:
            _log({"slug": slug, "query": None, "result": "blocked", "rule": getattr(exc, "rule", None)})
            continue
        except SearchCapReached:
            break
        except Exception as exc:  # a provider error must not lose the other queries
            _log({"slug": slug, "query": query, "result": "error", "error": type(exc).__name__})
            continue
        used.append(query)
        _log({"slug": slug, "query": query, "result": "ok", "results": len(results)})
        for item in results:
            found.append({"query": query, "title": item.get("title", ""), "url": item.get("url", ""),
                          "content": (item.get("content") or item.get("snippet") or "")[:1800]})
    material = "\n\n".join(f"[{i + 1}] {f['title']}\n{f['url']}\n{f['content']}" for i, f in enumerate(found))
    report = client.models.generate_content(model=model, contents=(
        f"{CONTEXT}\n\nResearch topic: {brief}\n\nBelow are {len(found)} search results, numbered. Write a report "
        "for the team in English, at most 900 words, plain and concrete, that they can act on in the next hours: "
        "(1) the five findings that matter most for us, each with what to do about it; (2) a short checklist; "
        "(3) what the sources disagree on or what remains uncertain. Rules: use ONLY what the results say; cite "
        "every claim with its result number in square brackets; where the results do not cover something the topic "
        "asked for, say so instead of filling the gap; no praise, no generic advice. Do not copy long passages.\n\n"
        f"SEARCH RESULTS:\n{material}"))
    sources = "\n".join(f"{i + 1}. [{f['title'] or f['url']}]({f['url']})" for i, f in enumerate(found))
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    body = (f"# {slug.replace('-', ' ').capitalize()}\n\n"
            f"*Written by {model} from {len(found)} Tavily results for {len(used)} queries, {stamp}. "
            "Not checked by a human: follow the source links before relying on a claim.*\n\n"
            f"{(report.text or '').strip()}\n\n## Queries\n\n" + "\n".join(f"- {q}" for q in used)
            + f"\n\n## Sources\n\n{sources}\n")
    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / f"{slug}.md").write_text(body, encoding="utf-8")
    return f"{slug}: {len(used)} queries, {len(found)} results, {len(body)} characters"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("slugs", nargs="*", help="topics to run (default: all)")
    parser.add_argument("--per-topic", type=int, default=6)
    parser.add_argument("--model", default="gemini-4-neon")
    args = parser.parse_args()
    settings = load_settings()
    key = settings.gemini_keys[0]
    client = genai.Client(api_key=key, http_options={"api_version": "v1beta", "timeout": 180_000})
    topics = {s: TOPICS[s] for s in (args.slugs or TOPICS)}
    search = TavilySearch(settings.tavily_key, RESEARCH_DIR / "cache", terms=load_case_terms("practice"),
                          max_searches=args.per_topic * len(topics))
    with cf.ThreadPoolExecutor(3) as pool:
        jobs = {pool.submit(research, s, b, client, search, args.model, args.per_topic): s for s, b in topics.items()}
        for job in cf.as_completed(jobs):
            try:
                print(job.result())
            except Exception as exc:
                print(f"{jobs[job]}: failed ({type(exc).__name__})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
