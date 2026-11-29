# Voice in Audit Clue (Gradium)

**Where it sits.** An AI agent runs the investigation; a human reviews each case before anything is sent. Voice is
in that review step. "Read aloud" in a case's briefing drawer reads out who the person is, what is alleged, the
documented amount, the three elements (one sentence each), who is not to blame and what the reviewer has to decide,
in about a minute. If there is an AI explanation it comes after, starting with "AI briefing, not evidence". With
"Announce new alerts" switched on, the board says each new case that needs a human once ("Cyrus C. Halworth is ready
for your review. Forty-two thousand dollars documented over three payments."). The operating agent can say a short
line (MCP `say`) when a decision has waited two minutes. You can also ask a case question by voice.

**Why.** The reviewer's eyes belong on the documents: the payee setup, the bank letter, the change log. Hearing
the case while reading them saves going back and forth between the summary and the evidence. Announcements stop a
case from waiting unseen while everyone watches another screen.

**What is sent to Gradium.** Only the sentence being spoken: names, roles, amounts and dates of the (synthetic)
case, with amounts and dates written out as words. Ids (doc-…, GJ-…, ACCT-…, employee ids) are never read out
("account ending seven seven one nine"), and bracketed citations are dropped. For a spoken question, the recording
is sent. The key stays in the API server process; the browser only gets audio, fetched with its bearer token.

**Try it.** Put `GRADIUM_API_KEY` in `.env` and start the API (`uv run python -m auditclue.api --dataset practice`)
and the board. Open a case, click Brief me, then ▶ Read aloud; switch on 🔈 Announce new alerts; click 🎙 Speak to ask.
To call it directly: `curl -H "Authorization: Bearer $UI_TOKEN" "http://127.0.0.1:8000/cases/<H-…>/briefing/audio?format=opus" > b.ogg`.

**Limits.** REST TTS (`POST https://api.gradium.ai/api/speech/tts`, flagship voice "Marlowe") and STT
(`/api/speech/asr`); no streaming. Every audio file is cached on disk, so hearing it again costs nothing. There are
at most 200 Gradium calls per run. Without a key, or when Gradium fails, the routes answer `503 voice_unavailable`
and the rest of the board works as before. English only. The browser plays audio only after a click (autoplay rules).
We checked that each file decodes and that its length fits its word count; nobody has listened to them yet.
