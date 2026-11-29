# Trailer voice and sound

*Written by gemini-4-neon from 30 Tavily results for 6 queries, 2026-11-29 02:57 UTC. Not checked by a human: follow the source links before relying on a claim.*

# Trailer Audio, Subtitles, and Noir Grading

## 1. Five Findings That Matter Most

**1. Use Gemini 3.8 Flash TTS with `Algenib` for the gravelly narrator.**
`gemini-3.8-flash-tts` (or `gemini-3.8-flash-lite-tts`) generates single- or multi-speaker speech [1][5] and provides `Algenib`, a prebuilt male, gravelly voice [1][3][4][5]. The Gemini API streams 24 kHz, 16-bit mono raw PCM [2]; Replicate outputs 24 kHz mono `wav` or `mp3` [1].
*What to do:* Write conversational lines with clear punctuation and pauses [1][4][7]. Run a first take with `Algenib` and an empty `style`, since punctuation and voice character handle most delivery [1][4]. Add a brief `style` / `speechMetadata` prompt (e.g., `"Low and weary, almost to himself."`) only to fix misses [1][2][4][5]. Keep inline tags sparse (e.g., one sigh or pause) to avoid an acted sound [4][6], and check regenerated lines against adjacent clips for continuity [6].

**2. Pull noir jazz and rain audio from Pixabay, not YouTube ambience streams.**
Pixabay lists 1,763+ royalty-free / "no copyright" noir tracks, including dark jazz and rain-backed pieces (*Rainy City Jazz Noir*, *Neon Rain*) [12]; Storyblocks also offers royalty-free film noir music and rain SFX [11]. Retrieved YouTube noir ambience videos claim original authorship or explicitly prohibit reuse [14][15].
*What to do:* Source tracks from Pixabay (or Storyblocks if accessible) and avoid YouTube rips [11][12][14][15]. Check the licence on the track’s download page before use, as these results do not state CC0 or public-domain terms [11][12].

**3. Duck music with FFmpeg `sidechaincompress` and normalize to -14 LUFS.**
`sidechaincompress` lowers music (first input) using a split voice track (`asplit=2`, second input) as key; reversing inputs silently ducks the voice under the music [16][17]. Both inputs need matching format (`aformat=sample_rates=48000:channel_layouts=stereo`) [16][17].
*What to do:* Put `-stream_loop -1` before a short music file, set music to `volume=0.4`, and chain `sidechaincompress=threshold=0.03:ratio=8:attack=5:release=400:makeup=1`, `amix=inputs=2:duration=first:normalize=0`, and `loudnorm=I=-14:TP=-1.5:LRA=11` [16]. Add `afade` for intro/outro fades [19]. If nothing ducks, measure speech with `ffmpeg -i voice.wav -af volumedetect -f null -` and set `threshold` below `mean_volume` (or raise `level_sc`) [17]. If music pumps between words, raise `release` to `800` ms [16].

**4. Burn SRT subtitles with FFmpeg `subtitles` after checking `libass` and canvas scaling.**
`-vf "subtitles=subs.srt" -c:v libx264 -crf 23 -c:a copy` burns captions without re-encoding audio [21][23], but requires `--enable-libass` (default Homebrew `ffmpeg` on Mac lacked it; `ffmpeg-full` includes it) [21][23][25]. `force_style` takes ASS key-value pairs where `Fontsize` and `MarginV` scale to a 384×288 canvas, not video pixels, and colors use ABGR order [21].
*What to do:* Run `ffmpeg -h filter=subtitles` first [21]. Pass an absolute SRT path [22], add `BorderStyle=4,BackColour=&H80000000` for a 50% black backing box on busy backgrounds [22], and test one clip to tune `Fontsize` and `MarginV` [21].

**5. Target luma-only FFmpeg `noise` for film grain, and get full B&W commands elsewhere.**
FFmpeg’s `noise` filter adds film grain; `c0s` restricts noise to luma (avoiding color noise from `alls`), with temporal (`t`) and uniform (`u`) flags [30]. Other notes reference desaturation, luma-band masking via deflate/dilation [27], and `hue` for monochrome noise [28].
*What to do:* Use `c0s` with `t`/`u` flags instead of `alls` [30], and look up complete runnable syntax for `noise` and black-and-white grading outside these results, which omit working commands [26][27][28][30].

## 2. Short Checklist

- [ ] Synthesize narration via `gemini-3.8-flash-tts` + `Algenib` (empty `style` first, short `speechMetadata` tweaks, minimal tags) [1][2][4][5][6].
- [ ] Download noir jazz/rain audio from Pixabay; confirm licence terms on-page [12].
- [ ] Run `ffmpeg -h filter=subtitles` to verify `--enable-libass` [21][25].
- [ ] Mix voice + looped music: `aformat` → `asplit=2` → `sidechaincompress` (`[music][key]`) → `amix=inputs=2:duration=first:normalize=0` → `loudnorm=I=-14:TP=-1.5:LRA=11` [16][17].
- [ ] Check ducking on playback; run `volumedetect` if inactive or raise `release` to `800` ms if pumping [16][17].
- [ ] Burn SRT with `-c:a copy`, absolute path, and `BorderStyle=4,BackColour=&H80000000`; verify sizing on a test frame [21][22][23].
- [ ] Obtain complete `noise` (`c0s`, `t`, `u`) and B&W filter syntax outside these results before final render [26][28][30].

## 3. Disagreements, Uncertainties, and Gaps

- **Ducking settings conflict:** Sources advise ducking by 8–12 dB (`threshold=0.03:ratio=8:attack=5:release=400`) [16], 3–5 dB [20], `attack=20:release=500` [17], `threshold=0.003:ratio=20` [18], or `threshold=0.02:ratio=20:attack=5:release=200` [19]. Fixed non-ducked music uses `volume=0.15` [16][19].
- **Loudness targets differ:** `-14` LUFS for YouTube/TikTok/Spotify [16][17] versus `-16` LUFS for podcasts/general EBU R128 chains [17][19].
- **CC0 / public-domain gap:** No result lists CC0 or public-domain noir jazz or rain sources, Pixabay’s exact licence terms, or Storyblocks’ pricing [11][12].
- **Non-Gemini gravelly voice gap:** Other TTS tools appear (ElevenLabs, Qwen3-TTS, Narration Box, Typecast, Azure, Polly, OpenAI) [6][7][9][10], but none of these results name a gravelly prebuilt voice outside Gemini’s `Algenib` [1][3][5].
- **B&W film-grain command gap:** No result provides a working FFmpeg filter chain for black-and-white grading plus grain—the `noise` example is truncated [30], the masked-grain gist lacks CLI commands [27], and the `geq` snippet errored [26].

## Queries

- Google Gemini text to speech gravelly narrator voice API
- text to speech prompt engineering pacing pauses dramatic narration
- public domain creative commons zero noir jazz rain ambience audio
- ffmpeg audio ducking sidechain compression loudnorm voiceover background music
- ffmpeg burn styled subtitles hardcode video filter command
- ffmpeg black and white monochrome film grain noise filter grading

## Sources

1. [Gemini 3.8 Flash TTS: text-to-speech API by Google](https://replicate.com/google/gemini-3.8-flash-tts)
2. [Text-to-speech generation (TTS) using the Gemini API | Firebase AI Logic](https://firebase.google.com/docs/ai-logic/generate-speech)
3. [How to prompt Gemini 3.1's new text to speech model - DEV Community](https://dev.to/googleai/how-to-prompt-gemini-31s-new-text-to-speech-model-24bb)
4. [Google TTS: 12 Gemini 3.8 Voice Prompts to Copy | each::labs](https://www.eachlabs.ai/blog/google-tts-gemini-3-8-voice-prompts)
5. [Generate speech with Gemini TTS | Gemini Enterprise Agent Platform | Google Cloud Documentation](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/text-to-speech/overview)
6. [AI Voice With Emotion Control | Narration Box](https://narrationbox.com/blog/ai-voice-with-emotion-control)
7. [Best practices | ElevenLabs Documentation](https://elevenlabs.io/docs/overview/capabilities/text-to-speech/best-practices)
8. [Prompt Engineering Guide: Scriptwriting Prompt Guide](https://digitalcommons.collin.edu/cgi/viewcontent.cgi?article=1003&context=genai)
9. [Best Expressive Text-to-Speech Tools for Natural Emotional Voices | Typecast](https://typecast.ai/learn/expressive-text-to-speech-tools-review)
10. [How To Design AI Voices in Minutes Using Qwen3-TTS](https://getstream.io/blog/qwen3-voice-design)
11. [Download Film Noir Royalty-Free Music & Sound Effects - Page 7 ...](https://www.storyblocks.com/audio/search/film%2Bnoir?page=7)
12. [Noir Music | No Copyright Song & MP3 Free Downloads - Pixabay](https://pixabay.com/music/search/noir)
13. [Noir Jazz with Rain & City Nights | Jazz for Relaxation](https://www.youtube.com/watch?v=NSKm9K6xFhU)
14. [Film Noir Detective Office ASMR Ambience (rain on window, typewriter, smooth jazz)](https://www.youtube.com/watch?v=k8RXOsdAQnM)
15. [Rainy Night Coffee Shop Ambience with Relaxing Jazz Music and Rain Sounds - 8 Hours](https://www.youtube.com/watch?v=c0_ejQQcrwI)
16. [Add Background Music to Video with FFmpeg, or One API Call](https://www.ffmpeg-micro.com/blog/add-background-music-to-video-with-ffmpeg-or-one-api-call)
17. [Fixed music volume is a compromise. FFmpeg audio ducking isn't.](https://www.ffmpeg-micro.com/blog/fixed-music-volume-is-a-compromise-ffmpeg-audio-ducking-isn-t)
18. [Advanced Audio Processing in FFmpeg – Complete Guide](https://ffmpeglab.com/articles/ffmpeg-advanced-audio-processing.html)
19. [awesome-video-skills/skills/音频处理/audio-mixing.md at main · Serennity007/awesome-video-skills · GitHub](https://github.com/liangzhengtao/awesome-video-skills/blob/main/skills/%E9%9F%B3%E9%A2%91%E5%A4%84%E7%90%86/audio-mixing.md)
20. [Optimizing Audio for Short-Form Video: Loudness Standards (LUFS ...](https://billoxd.site/articles/audio-optimization-short-form-video-lufs-limiting-guide)
21. [How to Burn Subtitles Into a Video (Hardcode SRT, Free)](https://loopdesk.ai/blog/how-to-burn-subtitles-into-video)
22. [Burn captions / subtitles into video with FFmpeg](https://www.mpegflow.com/recipes/burn-captions-into-video)
23. [FFmpeg subtitles Filter Reference: Burn & Style Subtitles](https://www.ffmpeg-micro.com/blog/ffmpeg-subtitles-filter-guide)
24. [How to Add Subtitles to a Video with FFmpeg](https://www.youtube.com/watch?v=a3BfFk2vXBg)
25. [HowToBurnSubtitlesIntoVideo - FFmpeg Wiki](https://trac.ffmpeg.org/wiki/HowToBurnSubtitlesIntoVideo)
26. [FFmpeg film grain - Stack Overflow](https://stackoverflow.com/questions/48821220/ffmpeg-film-grain)
27. [FFmpeg: Ultimate film grain · GitHub](https://gist.github.com/logiclrd/287140934c12bed1fd4be75e8624c118)
28. [Simulating TV noise - ffmpeg - Stack Overflow](https://stackoverflow.com/questions/15792105/simulating-tv-noise)
29. [Using ffmpeg to denoise (reduce film grain)](https://superuser.com/questions/1547426/using-ffmpeg-to-denoise-reduce-film-grain)
30. [Creating Vintage Video Filters with FFmpeg - zayne.io](https://zayne.io/articles/vintage-camera-filters-with-ffmpeg)
