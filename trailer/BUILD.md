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
2. **Record the desk game** (`/desk`, task 69) with `desk-demo.js` (task 69's script plus timing marks, a 3 s held
   breath before Authorise and the shift report at the end; copy in `trailer/desk-demo.js`):
   `node trailer/desk-demo.js <web> <api> <token file> <run dir>/snapshot.json F-p-00339 desk.webm` - it writes
   `desk.webm.marks.json`; put those seconds into `DESK_CUTS` in `build.py`. It authorises the finding for real in
   the scratch approvals file: reset (delete approvals.jsonl, restart the API) before another take.
   **Record the board** (`trailer/record.js`, Playwright + headless Chromium, 1920x1080 at device scale 2, virtual time at 30 fps:
   each frame sets cursor/scroll/zoom for t = n/30 and takes one screenshot; unchanged frames are hard links):
   ```bash
   export WEB=http://localhost:13066 API=http://127.0.0.1:18797 PLAYWRIGHT=<.../node_modules/playwright> CHROME=<chrome-headless-shell>
   node trailer/record.js trailer/out/frames            # all beats; or name some: B06 B07
   ```
   B13/B14 approve and authorise one finding: before recording them again, delete `<scratch>/out/approvals.jsonl` and
   restart the API server. The board must be in the noir skin (`&theme=noir`, set by the recorder).
3. **Narration** (**narration: a voice designed with Gradium Voice Design**): `trailer/tts.py`. The narrator is the
   Gradium Voice Design candidate the team lead approved by ear, `vox_emb_rENDLzFmWxwGgC54` (NARRATOR_VOICE.txt):
   REST `POST https://api.gradium.ai/api/speech/tts`, `model_name "default"`, `output_format "wav"`, `only_audio true`,
   `json_config {"padding_bonus": 1.0, "temp": 0.0}`, **one request per sentence** (each <= 100 characters, no
   `<break>` inside a request), sentences joined with 0.45 s of silence (longer where `lines.tsv` has a longer
   `<break>`), anything after a 0.7 s silence inside a sentence file dropped (a stray artefact was seen once), no
   pitch shift or EQ, loudness normalisation only. temp 0 is deterministic, so a regenerated line sounds the same.
   Cached per sentence in `out/tts-cache/`. Fallback: `build.sh --voice gradium:2rvLkgYrTjtRKncj --fx` (catalogue
   voice "Warren", whole lines, `VOICE_FX`), or `--voice gemini:Charon` (Gemini TTS `gemini-3.8-flash-tts`).
   Auditions: `out/voice_audition/README.txt`. No line is sped up: lines were shortened until the cut was ~2:00.
4. **Assemble**: `trailer/build.sh --frames <frames> --desk desk.webm [--voice gradium:<id>|gemini:<name>] [--cut full|60] [--fx]` runs
   `trailer/build.py`, which prints every ffmpeg command. In short:
   - each beat: `ffmpeg -framerate 30 -i <beat>/f%05d.jpg -vf scale=1920:1080:flags=lanczos,format=yuv420p -c:v libx264 -crf 18`
   - concat (`-f concat -c copy`); subtitles from `lines.tsv` at each line's start, split into cues of <= 84 characters
   - audio graph: rain = pink noise `highpass 900, lowpass 7000` (louder on the opening and end card); stamp thud =
     0.5 s brown noise `lowpass 160` with a fast fade, at the Authorize click; music = Lyria bed from the run bar on,
     out 1.2 s before the 2.5 s silence, back softly under the end card; narration lines `adelay`ed to their beats;
     `sidechaincompress=threshold=0.03:ratio=8:attack=30:release=600` ducks the music under the voice;
     `loudnorm=I=-13:TP=-1.5:LRA=11,alimiter=limit=0.89` (one-pass loudnorm lands about 1 dB low on this mix; measured result -14.1 LUFS, peak -0.6 dBFS)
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

1. Point step 1 at a scratch COPY of the Final run's export (its own API port, UI token, `--twofa offline`, a fresh
   approvals file): the desk take and B13 authorise a finding for real in that approvals file, so never record them
   against the live Final server.
2. Pick an expense-claim finding for the desk take and set `CASE_EXPENSE` / `CASE_PAYEE` (an approval/payee case with
   a cleared person) for record.js. Record: `node trailer/desk-demo.js <web> <api> <token file> <copy>/snapshot.json
   <finding id> desk.webm` (40 s) and `node trailer/record.js <frames> B02 B04 B07 B09 B10 B11` (three processes in
   parallel: about 8 minutes); copy the take's marks into `DESK_CUTS` in build.py.
3. Edit the `[FILL]` places: `lines.tsv` (ledger lines, units, minutes, names, amounts, quotes; delete those lines'
   wavs in `out/vo-gradium-vox_emb_rENDLzFmWxwGgC54-s-padding_bonus1.0-temp0.0/`), the card texts in `record.js`
   (B01, B05, B08, B15; re-record those four: 1 minute) and SCRIPT.md.
4. `trailer/build.sh --frames <frames> --desk desk.webm` (about 5 minutes) and the contact sheet (step 5).
