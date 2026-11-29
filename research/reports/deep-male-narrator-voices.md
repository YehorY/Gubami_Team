# Deep male narrator voices

*Written by gemini-4-neon from 30 Tavily results for 6 queries, 2026-11-29 03:48 UTC. Not checked by a human: follow the source links before relying on a claim.*

### 1. Five Findings That Matter Most (and What to Do)

**1. Start with Gemini TTS—specifically `Algenib` ("Gravelly") and the Voice Library filter.**
Gemini TTS provides 30 core prebuilt voices with one-word labels, including `Algenib` ("Gravelly"), `Gacrux` ("Mature"), `Charon` ("Informative"), `Schedar` ("Even"), `Sulafat` ("Warm"), and `Kore`/`Orus`/`Alnilam` ("Firm") [4]. However, the results do not list gender or pitch for those 30 names [4]. Beyond the 30 core voices, the Extended Voice Library can be queried via `client.voices.list` using `language_code`, `gender`, `pitch=["low"]`, `contexts`, `type_=["prebuilt"]`, and `search` to retrieve each voice's `id`, `gender`, `pitch`, and `description` [1][4].
*What to do:* Audition `Algenib`, `Gacrux`, `Charon`, and `Schedar` directly on the Google AI Studio speech page (free unless a paid API key is linked) [3], and run `client.voices.list` filtered by English and `pitch=["low"]` to find a low male voice ID [4].

**2. Match prompting and pause syntax to the exact Gemini TTS model you run.**
Gemini 3.1 Flash TTS uses natural-language `### DIRECTOR'S NOTES` (`Style:`, `Accent:`, `Pacing:`) plus square-bracket inline tags like `[very slow]`, `[very slowly]`, `[short pause]`, `[long pause]`, `[whispers]`, `[neutral]`, and `[sarcastically, one painfully slow word at a time]` [2][17][19]. Two square-bracket tags must never sit directly next to each other; separate them with text or punctuation [17]. Gemini 3.8 Flash TTS puts sustained delivery in `speech_metadata.style` (e.g., `"speaking slowly"`, `"sarcastic"`) and point-in-time cues in angle brackets (e.g., `<short pause>`), with commas, dashes (`--`), and ellipses (`...`) for hesitation [3][16]. Accents should be specified in style prompts rather than the language setting, using specific regional descriptions [17][19].
*What to do:* Lock one model version first. Combine noir delivery cues from the sources—such as `"tired night-shift radio host"` [2], `"flat, knowing delivery"`, `"deadpan cynic, slow and unbothered"` [21], or `"terse, knowing, deadpan"` `"flat monotone"` [25]—with Google AI Studio's `"The Drift"` (slow, long pauses for breath) or `"Staccato"` (short, clipped sentences with distinct pauses) pacing style [19][20]. If using Cloud TTS controls, set `Speed` below `1` and sample rate to `44,100 Hz` [18].

**3. Gradium has a large multilingual catalog, but the results do not identify specific deep male voice IDs.**
Gradium streams speech in English (American, British, Irish), French, German, Spanish, and Portuguese [8][11]. Its catalog contains over 1,000 voices [11], though Venice exposes 12 named IDs (`Alice`, `Davi`, `Elise`, `Emma`, `Eva`, `Jack`, `Kent`, `Leo`, `Maximilian`, `Mia`, `Sergio`, `Valentina`) without gender or character descriptions [7], and LiteLLM maps OpenAI voice names (`alloy`, `onyx`, etc.) to gender-matched English Gradium voices [6].
*What to do:* If you test Gradium, list its catalog using `GradiumTTS.listVoices({ apiKey })` in `@micdrop/gradium` (returns `id`, `name`, `languages`, `gender`, `description`) [11] or the `GET` Voices endpoint with `x-api-key` and `include_catalog=true` [12] (or `ptts --list-voices` for on-device Phonon voices [15]). Tune speed via `jsonConfig.padding_bonus` (`-4.0` to `4.0`) [11].

**4. Use FFmpeg's `rubberband` filter—not `asetrate`—for pitch deepening.**
FFmpeg's `rubberband` filter (requires compilation with `--enable-librubberband`) shifts `pitch` independently of `tempo` and exposes `formant` (`preserved` or `shifted`) and `pitchq` (`quality`, `speed`, `consistency`) [27][30]. The alternative `asetrate` + `atempo` approach changes sample rate by a fraction (e.g., `3/4`) and compensates tempo, but its author explicitly notes uncertainty about signal degradation from filter ordering [29].
*What to do:* Verify `--enable-librubberband` in your FFmpeg build and test slight downward `pitch` factors with `pitchq=quality`, comparing `formant=preserved` against `formant=shifted` [27][30].

**5. Apply FFmpeg EQ before compression to warm the voice and remove boxiness.**
EQ should run before compression in the filter chain [26]. FFmpeg's `equalizer` filter can add bass warmth around `100 Hz` (example: `equalizer=f=100:width_type=h:width=80:g=6`) and cut nasal/boxy mids at `1000 Hz` (`equalizer=f=1000:width_type=h:width=200:g=-8`) [28]. Another voice chain uses `anequalizer` to boost `250 Hz` (`+2 dB`, `w=100`) and cut `700 Hz` (`-5 dB`, `w=500`), while noting to remove noise above `10 kHz` and watch low-end cutoffs on deeper male voices [26]. After EQ, compression (`ratio=20` as a near-limiter) plus `makeup=6` evens out levels [26].
*What to do:* Put `equalizer` before compression, tune gains experimentally rather than blindly copying tutorial values, and check the frequency plot in Audacity [26].

---

### 2. Action Checklist (Next Hours)

1. Open Google AI Studio's speech page [3]; audition `Algenib`, `Gacrux`, `Charon`, and `Schedar` [4], or run `client.voices.list` filtered by `pitch=["low"]` and `type_=["prebuilt"]` [4].
2. Confirm whether you are calling Gemini 3.1 (`[...]` tags, director's notes) [17][19] or 3.8 (`speech_metadata.style`, `<...>` tags) [3][16].
3. Format the 2-minute script with commas, `--`, and `...` for hesitation [16], plus slow, deadpan style instructions [2][21][25] and `"The Drift"` or `"Staccato"` pacing [20].
4. Generate WAV or high-sample-rate audio (`44,100 Hz` if using Cloud TTS) [6][18].
5. Run FFmpeg: apply `rubberband` (`pitch`, `formant`, `pitchq=quality`) if compiled in [27][30], then `equalizer` (low warmth around `100–250 Hz`, mid cut around `700–1000 Hz`) before compression [26][28].
6. Keep Gradium as fallback only if Gemini fails: query `GradiumTTS.listVoices` [11] or `GET` Voices (`include_catalog=true`) [12] to find a male English ID and test `padding_bonus` [11].

---

### 3. Disagreements, Gaps, and Uncertainties

* **Missing voice metadata:** No source gives gender or pitch for Gemini's 30 core prebuilt voices [4], nor a catalog table of Gradium voices with gender, language, ID, and tone (only 12 unannotated Venice names [7] and two sample IDs [8][11]).
* **Gemini version discrepancies:** August 2026 docs describe `gemini-3.1-flash-tts-preview` with 90+ languages, preview status (no SLA, tighter rate limits), and no voice cloning [2], while another source covers `Gemini 3.8 Flash TTS` with 130+ languages and custom voice replication [3]. Language counts also conflict across sources (`70+` [17], `90+` [2], `130+` [3]).
* **Extended Voice Library size:** Firebase docs cite 2,000+ curated preset voices [1], whereas a review states developer docs/changelog only account for 150+ [3].
* **Gradium gaps:** Results omit the exact REST URL path for `GET` Voices [12], do not specify whether positive or negative `padding_bonus` slows speech [11], and do not state whether Gradium supports style prompts or pause tags.
* **FFmpeg gaps and source errors:** Results provide no tested `rubberband` pitch numbers guaranteed to avoid artefacts [27][30] and no complete compressor filter command (only referencing `ratio=20` and `makeup=6` [26]). In [26], the `anequalizer` code sets `g=2` at `2000 Hz` while the text claims it attenuates by `2 dB`. In [29], `asetrate=441003/4` omits the multiplication operator.

## Queries

- Google Gemini text to speech prebuilt voices list descriptions
- Gradium text to speech API voices list gender language
- Gradium TTS API list voices endpoint voice id catalogue
- Gemini text to speech style prompt instructions pauses speed
- prompting text to speech film noir detective slow deadpan delivery
- ffmpeg deepen warm voice pitch shift equalizer compression without artifacts

## Sources

1. [Text-to-speech generation (TTS) using the Gemini API | Firebase AI Logic](https://firebase.google.com/docs/ai-logic/generate-speech)
2. [Gemini TTS Explained: 3.1 Flash Preview Voices, Pricing, and Limits (2026)](https://invideo.io/blog/gemini-tts-ai-voice)
3. [Google AI Studio Text To Speech 2026: Free? Gemini 3.8 TTS](https://aitoolanalysis.com/google-ai-studio-text-to-speech-review)
4. [Google AI Studio](https://aistudio.google.com/docs/speech-generation)
5. [Gemini TTS - Free Online AI Text to Speech Generator](https://www.geminitts.net)
6. [Gradium Text-to-Speech API with LiteLLM | liteLLM](https://docs.litellm.ai/docs/providers/gradium)
7. [Text-to-Speech Models | Venice API Docs](https://docs.venice.ai/models/text-to-speech)
8. [Gradium TTS | LiveKit Documentation](https://docs.livekit.io/agents/models/tts/gradium)
9. [Voice Localization - Gradium API](https://docs.gradium.ai/guides/voices/voice-localization)
10. [Supported voices and languages  |  Cloud Text-to-Speech  |  Google Cloud Documentation](https://docs.cloud.google.com/text-to-speech/docs/list-voices-and-types)
11. [Gradium TTS in Node.js | Micdrop](https://micdrop.dev/docs/text-to-speech/gradium)
12. [Get Voices - Gradium API](https://docs.gradium.ai/api-reference/endpoint/get-voices)
13. [Gradium Text-to-Speech API with LiteLLM | liteLLM](https://docs.litellm.ai/docs/providers/gradium)
14. [Migrate from Fish Audio - Gradium API](https://docs.gradium.ai/guides/migration/fish-audio)
15. [Releases · gradium-ai/xn-ptts · GitHub](https://github.com/gradium-ai/xn-ptts/releases)
16. [Gemini TTS prompting guide | Gemini Enterprise Agent Platform | Google Cloud Documentation](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/text-to-speech/prompting-guide)
17. [Gemini 3.1 Flash TTS on Google Cloud | Google Cloud Blog](https://cloud.google.com/blog/products/ai-machine-learning/gemini-3-1-flash-tts-on-google-cloud)
18. [Gemini-TTS | Cloud Text-to-Speech | Google Cloud Documentation](https://docs.cloud.google.com/text-to-speech/docs/gemini-tts)
19. [How to prompt Gemini 3.1's new text to speech model - DEV Community](https://dev.to/googleai/how-to-prompt-gemini-31s-new-text-to-speech-model-24bb)
20. [Gemini 3.1 Flash TTS Prompt Guide｜npaka](https://note.com/npaka/n/n4cc609d2f054?hl=en)
21. [Cynical AI voice generator, dry and jaded voices - Morphic](https://morphic.com/resources/voices/cynical-voices)
22. [Parody Film: What Is Parody? Spoof Movies & Examples](https://flashboards.yaroflasher.com/learn/genres/parody-film)
23. ["My best celebrity impression" Hinge Answers - ReplySmooth](https://replysmooth.com/tools/hinge-prompts/my-best-celebrity-impression)
24. [12 AI Video Prompts to Copy-Paste in 2026 | StoryIntoVideo](https://storyintovideo.com/blog/ai-video-prompts)
25. [Film Noir and the Great Depression in High Sierra (1941) and This Gun for ...](https://www.joeldinerstein.com/s/JoelDinersteinCoolFilmNoir.pdf)
26. [FFmpeg - Ultimate Guide | IMG.LY Blog](https://img.ly/blog/ultimate-guide-to-ffmpeg)
27. [Ubuntu Manpage: ffmpeg-filters - FFmpeg filters](https://manpages.ubuntu.com/manpages/stonking/man1/ffmpeg-filters.1.html)
28. [50 ffmpeg Command Examples](https://www.thinkmelt.com/50-ffmpeg-command-examples)
29. [ffmpeg change voice pitch frequency · GitHub](https://gist.github.com/jrichardsz/7f6fa3f69caaf6fa6d83eed7885f0031)
30. [FFmpeg Filters Documentation](https://ffmpeg.org/ffmpeg-filters.html)
