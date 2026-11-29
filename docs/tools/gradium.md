# Gradium (voice)

Part of the [tools hub](../TOOLS.md). The user-facing description is [docs/VOICE.md](../VOICE.md).

## What we use it for

The reviewer keeps their eyes on the documents and hears the case: the briefing's facts read aloud, a new
human alert announced in one sentence, and the operating agent's short spoken notes. A spoken question can be
transcribed and answered like a typed one. Gradium does the text-to-speech and the speech-to-text.

## Where it runs

- `auditclue/voice.py` (added in `ae42452`, spoken briefing fixed in `172df02`):
  - `ear_text`: prepares text for the ear. Amounts and dates become words. Ids (`doc-…`, `GJ-…`, `ACCT-…`, `p-…`)
    are never read out; an entry or account becomes "ending" plus its last four digits. Bracketed citations are
    dropped. `<break>` pauses go between sections.
  - `spoken_facts`, `spoken_ai`, `alert_sentence`, `briefing_script`: what is spoken for a case, an alert or the
    labelled AI part.
  - `Voice.speak`: `POST https://api.gradium.ai/api/speech/tts`, with chunks under the 1,500-character request
    limit cut at sentence ends and the wav chunks joined. The ASR call is `POST /api/speech/asr`.
- Routes on the API server (`install_routes` in `voice.py`, wired in `auditclue/api.py`):
  `GET /cases/{id}/briefing/audio`, `GET /voice/alert/{id}`, `POST /voice/say`, `GET /voice/said`,
  `POST /cases/{id}/ask/audio`.
- The board (`2f10d69`): `web/src/components/ReadAloud.tsx` ("Read aloud" in the briefing drawer),
  `VoiceAnnouncer.tsx` ("Announce new alerts": each new human alert once), `PushToTalk.tsx` (ask by voice).
- MCP tool `say` (`c64ae53`, `auditclue/mcp_server.py`): the agent speaks one short line (at most 400 characters)
  through `POST /voice/say`, or saves the audio file when no board server runs.
- `trailer/`: the trailer brainstorms. The narration script and build notes are not in the repository at HEAD.
  <!-- pending: trailer/SCRIPT.md, trailer/BUILD.md (Task 66) -->

## Why it is in the core path

Gradium is in the review path, not in the decision path. It speaks what the board already shows: the case's
deterministic facts, the labelled AI part and alerts. It never changes a case, an approval or a send. Without
it the board works exactly the same, and the voice routes answer `503 voice_unavailable`.

## The rules we built around it

- **Prepared for the ear.** No id, document number or bracketed citation is spoken (`test_ids_and_citations_never_read_out`).
- **The key stays on the server.** `GRADIUM_API_KEY` is read in `voice.py` and never leaves the process: no
  response, log line or error message carries it (`test_no_secret_in_any_response`). The browser calls our API,
  never Gradium.
- **Cache.** Every synthesis is stored under `out/<dataset>/voice/` by SHA-256 of text, voice, speed and format.
  A re-listen costs nothing (header `X-Voice-Cached: 1`).
- **Caps.** At most 200 Gradium calls per run (`MAX_CALLS`), one retry per call, 45 s timeout. `POST /voice/say`
  allows one new line per 3 s and 60 per run. A spoken question is capped at 700 kB of audio, under the server's
  1 MiB body limit.
- **Log without content.** `voice/calls.jsonl` records time, characters and cached/ok, never the audio or the key.
- **Data.** Case data may be sent to Gradium for voice. This is a team decision for this event, where all case
  data is synthetic. The Tavily firewall is unchanged.

## See it yourself

Offline, no key, after `export` in [vonage.md](vonage.md):

```bash
uv run pytest tests/test_voice.py
uv run python -c "
from auditclue.voice import ear_text
print(ear_text('Cyrus C. Halworth (p-00326) entered account ACCT-314404213645 on the payee setup [doc-22cbd02efdf02ff91834]. The payment of 22,655.10 USD on 2025-01-17 went to that account.'))
"
```

Output on 29 Nov at HEAD `c64ae53`:

```
17 passed
Cyrus C. Halworth entered account ending three six four five on the payee setup. The payment of twenty-two
thousand six hundred fifty-five dollars ten on January seventeenth, twenty twenty-five went to that account.
```

With the API server from [vonage.md](vonage.md) running and no key, `GET /cases/<H-id>/briefing/audio` answers 503:

```
{"error":{"code":"voice_unavailable","message":"Voice is unavailable: no Gradium key is configured (GRADIUM_API_KEY)."}}
```

Audio needs `GRADIUM_API_KEY` in `.env`.

## Measured

| What | Number | Where measured |
|---|---|---|
| Voice tests | 17 passed | `pytest tests/test_voice.py` at `c64ae53`, 29 Nov |
| Spoken facts of one practice case | 180 words (207 before the fix in `172df02`) | `spoken_facts` on case `H-439d74a3e6`, scratch export, 29 Nov |
| Live Gradium calls, latency, characters | not measured in the repository. docs/VOICE.md says each file was checked to decode and to fit its word count, and that nobody has listened to them yet. | [docs/VOICE.md](../VOICE.md) |

## Limits and what we would do next

- The ear text is still rough in places. On the practice case above, `spoken_facts` at `c64ae53` lowercases a
  company name taken from a fact value ("jorbrook architects's money").
- REST only, no streaming. English only. The browser plays audio only after a click.
- No live measurement of voice quality or latency is in the repository.
