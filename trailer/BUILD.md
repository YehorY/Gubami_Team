# Building the noir trailer

Output: `trailer/out/audit-clue-noir-practice.mp4` (1920x1080, H.264, AAC, about 2:09, -14 LUFS) and
`...-720p.mp4`; `--cut 60` makes `...-60s.mp4`. Subtitles are burned in and also written as `.srt`.
`trailer/out/` is git-ignored (videos, frames, generated audio). Pipeline:

1. **Board data** (never the repo's `data/` or `out/`): a scratch copy of the practice case with the 84-unit cold start
   of task 58 (`state/pbc.jsonl` of 84 lines, no `accusations_manual.jsonl`, so findings are approvable), the account's
   earlier 327 units subtracted from `server_usage` so the run bar shows this run's 84, and a `state/loop.json` saying
   the loop stopped by itself ("no entry has a reason") as it did. Then:
   ```bash
   export AUDIT_CLUE_DATA_DIR=<scratch>/data AUDIT_CLUE_BASE_URL=http://127.0.0.1:18796 AUDIT_CLUE_TOKEN=dummy \
          AUDITCLUE_UI_TOKEN=<16+ chars>
   python stub.py <scratch>/data/practice 18796 stub.jsonl mode.json &      # local organiser stub; nothing leaves
   uv run python -m auditclue.run export practice --out <scratch>/out
   uv run python -m auditclue.api --run-dir <scratch>/out --dataset practice --twofa offline --port 18797 \
          --cors-origin http://localhost:13066 &
   (cd <scratch copy of web> && pnpm exec next dev -p 13066) &               # a copy, so the repo's .next is untouched
   ```
2. **Record** (`trailer/record.js`, Playwright + headless Chromium, 1920x1080 at device scale 2, virtual time at 30 fps:
   each frame sets cursor/scroll/zoom for t = n/30 and takes one screenshot; unchanged frames are hard links):
   ```bash
   export WEB=http://localhost:13066 API=http://127.0.0.1:18797 PLAYWRIGHT=<.../node_modules/playwright> CHROME=<chrome-headless-shell>
   node trailer/record.js trailer/out/frames            # all beats; or name some: B06 B07
   ```
   B13/B14 approve and authorise one finding: before recording them again, delete `<scratch>/out/approvals.jsonl` and
   restart the API server. The board must be in the noir skin (`&theme=noir`, set by the recorder).
3. **Narration**: `trailer/tts.py` (one line -> wav). Provider: Gradium when `GRADIUM_API_KEY` is set (environment or
   `.env`; uses the task-67 `auditclue.voice.Voice` cache when importable), else Gemini TTS (`gemini-3.8-flash-tts`,
   `api_version v1beta`). Voice: Gradium catalogue voice **Warren** `2rvLkgYrTjtRKncj`, speed 0.92
   (`padding_bonus` 0.32), pauses as `<break time="0.4s" />`. In the build each line is trimmed of edge silence,
   sped up 10 % (`atempo=1.1`) and given `VOICE_FX` (pitch -5 %, low shelf +3 dB at 120 Hz, low-pass 9 kHz, light
   compression, small room). Auditions: `trailer/out/voice_audition/README.txt`. **Narration: Gradium.**
4. **Assemble**: `trailer/build.sh [--voice gradium:<id>|gemini:<name>] [--cut full|60] [--no-fx]` runs
   `trailer/build.py`, which prints every ffmpeg command. In short:
   - each beat: `ffmpeg -framerate 30 -i <beat>/f%05d.jpg -vf scale=1920:1080:flags=lanczos,format=yuv420p -c:v libx264 -crf 18`
   - concat (`-f concat -c copy`); subtitles from `lines.tsv` at each line's start, split into cues of <= 84 characters
   - audio graph: rain = pink noise `highpass 900, lowpass 7000` (louder on the opening and end card); stamp thud =
     0.5 s brown noise `lowpass 160` with a fast fade, at the Authorize click; music = Lyria bed from the run bar on,
     out 1.2 s before the 2.5 s silence, back softly under the end card; narration lines `adelay`ed to their beats;
     `sidechaincompress=threshold=0.03:ratio=8:attack=30:release=600` ducks the music under the voice;
     `loudnorm=I=-14:TP=-1.5:LRA=11`
   - mux with `subtitles=<srt>:force_style=...` (Liberation Serif, light text on a translucent black box), `-crf 19`,
     AAC 192k, `+faststart`; then a 1280x720 copy.
5. **Check**: `ffmpeg -i <mp4> -vf "fps=1/5,scale=640:-1,tile=4x7" -frames:v 1 contact.jpg` and look at every tile.

## Generated assets (AI-generated originals)

- `cards/desk.jpg`: **gemini-3-pro-image** (Gemini API, v1beta), prompt: "A photograph-like cinematic still, 16:9: an
  empty wooden office desk at night under a single green-shaded desk lamp, a stack of ledger paper and manila folders,
  a wooden rubber stamp and an ink pad, a cold cup of coffee; rain running down a tall window in the background with
  slanted shadows of window blinds across the desk. High-contrast black and white, with one warm amber accent from the
  lamp light. No people, no text, no letters, no numbers, no logos. Lots of dark empty space in the centre and upper
  half for a title." Used only behind title cards (darkened). No usage terms came back with the response.
- `out/gen/jazz2.1.mp3` (116 s): **lyria-3-pro-preview** (the response reports model_version `lyria-3.5`), prompt:
  "Instrumental only, no vocals. Two-minute original slow late-night jazz cue for a dry detective-style narration:
  solo upright bass enters alone, then soft brushed snare and sparse minor-seventh piano chords, a muted trumpet plays
  a short lazy phrase in the middle, tension rises slightly, then it thins back to bass and brushes and ends on one
  unresolved minor chord. Around 64 BPM, quiet, plenty of space for a voice." `out/gen/jazz1.1.mp3` (31 s, lyria-3-clip-preview)
  is a spare. The responses carry no licence text; Google's Gemini API terms apply (generated output, SynthID
  watermark per Google's docs) - check them before any commercial use. No copyrighted music, footage or film audio.
- Rain and the stamp thud are synthesised with ffmpeg. Title-card rain is drawn on a canvas (`cards/card.html`).

## Tomorrow: the Final cut in under 30 minutes

1. Point step 1 at the Final run's export (`--run-dir out/final`, read-only, its own API port and UI token; do NOT
   approve real findings for the recording - record B13/B14 on a scratch copy of the export, or skip them and reuse
   today's practice clip with the card saying so).
2. Set `CASE_EXPENSE` and `CASE_PAYEE` to the Final's case ids (an expense claim and a payee/approval case with a
   cleared person) and re-record: `node trailer/record.js trailer/out/frames-final` (about 10 minutes; run three
   processes on different beats in parallel).
3. Edit the `[FILL]` lines in `SCRIPT.md` and the same ids in `lines.tsv` (ledger lines, units, minutes, names,
   amounts, quotes), the card texts in `record.js` (B01, B05, B08, B15), delete those lines' wavs in `out/vo/`.
4. `trailer/build.sh --frames trailer/out/frames-final` (about 5 minutes), then the contact sheet (step 5).
