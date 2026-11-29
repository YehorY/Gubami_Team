"""Task 66: assemble the noir trailer from recorded beat frames, the narration lines and the sound bed.

    python trailer/build.py --frames <frames dir> [--cut full|60] [--voice] [--out trailer/out]

Inputs: <frames>/<beat>/f00001.jpg... (trailer/record.js), trailer/lines.tsv (spoken text + subtitle per line),
trailer/out/vo/<line>.wav (made here with trailer/tts.py when missing: Gradium, else Gemini TTS),
trailer/out/gen/jazz2.1.mp3 (Lyria bed; optional - without it a synthesised bass line is used).
Everything else (rain, stamp thud) is synthesised with ffmpeg. Every ffmpeg command is printed before it runs.
"""

from __future__ import annotations

import argparse
import csv
import re
import shlex
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FPS = 30
TEMPO = 1.0  # the narrator is not sped up: lines are cut instead (team lead)

# beat, line spoken in it, offset of the line inside the beat (s). Beat lengths come from the recorded frames (a line
# longer than its footage holds the last frame; longer footage is cut to the line, except NO_TRIM beats).
# B* = the board's case view (record.js); D* = the desk game (/desk, desk-demo.js), cut from one take by DESK_CUTS.
BEATS = [
    ("B01", "L01", 0.8), ("B02", "L02", 0.3), ("B04", "L04", 0.3), ("B05", "L05", 0.5),
    ("D1", "LD1", 0.6), ("D2", "LD2", 2.4), ("D3", "L06", 0.3), ("B07", "L07", 0.3), ("B08", "L08", 0.4),
    ("B09", "L09", 0.3), ("B10", "L10", 0.3), ("B11", "L11", 0.3), ("D4", "LD4", 1.7), ("D5", "L14", 0.4),
    ("B15", None, 0.0),
]
CUT60 = ["B01", "B05", "D1", "D2", "D3", "D4", "D5", "B15"]  # B07 dropped (task 71): the staged phone beat made it 63.7 s
NO_TRIM = {"D4"}
# seconds in the desk takes (their .marks.json from desk-demo.js). D1-D3 come from the first take (--desk): the file
# slides in at 8.9, ACCUSE too early at 13.2, exhibits from 15.1, the exact words at 23.0. D4-D5 (marked "code") come
# from the staged-SMS take (--desk-code, desk-demo.js --stage-sms; task 71): the exact words at 23.54, the code dialog
# at 27.74, the phone moment from 28.44, the code typed 31.4-33.02, Authorise clicked at 36.02 (stamp 36.25), the shift
# report from 39.3. Without --desk-code the "code" cuts are taken from --desk. [FILL] for another take.
DESK_CUTS = {"D1": (5.0, 10.5), "D2": (10.5, 16.0), "D3": (16.0, 23.0), "D4": (24.3, 38.6, "code"),
             "D5": (39.4, 42.4, "code")}
# a zoom (x, y, w, h of the 1920x1080 take) for the desk beats whose small print matters: the sheet, the review
# exception and the lamps; on D5 the report's tiles (its practice note on the code is outside the frame: the trailer
# stages the Final's SMS, see the end-card footnote)
DESK_ZOOM = {"D2": (300, 349, 1300, 731), "D3": (300, 349, 1300, 731), "D5": (510, 147, 900, 506)}
STAMP_BEAT, STAMP_AT = "D4", 11.72  # the Authorise click inside D4; the stamp lands ~0.2 s later
SILENCE_FROM = 8.72  # inside STAMP_BEAT: the music is out from here (the line ends first), the near-silence before the stamp
# the phone notification inset (cards/phone.html rendered by desk-demo.js --stage-sms to <take>.phone.png, digits =
# the typed code): beat, appears at (s into the beat), stays (s), top-left of the PNG in the 1920x1080 frame (over the
# house rules column: never the code field or the evidence). Slides in from the right edge in 0.3 s and back out.
PHONE = ("D4", 4.14, 2.5, (1542, 616))
# The narrator the team lead approved by ear: a Gradium Voice Design candidate, one request per sentence (<= 100
# characters), json_config padding_bonus 1.0 / temp 0.0, 0.45 s between sentences, raw (NARRATOR_VOICE.txt).
VOICE = "gradium:vox_emb_rENDLzFmWxwGgC54"
NARRATOR_CONFIG = '{"padding_bonus": 1.0, "temp": 0.0}'
# Fallback: --voice gradium:2rvLkgYrTjtRKncj --fx  (catalogue voice "Warren", whole lines, VOICE_FX)
SPEED = 0.92
# toward a low, dry register without blurring words: pitch -5 %, low shelf, high cut, light compression, small room
VOICE_FX = ("asetrate=48000*0.95,aresample=48000,atempo=1.0526,bass=g=3:f=120,lowpass=f=9000,"
            "acompressor=threshold=-20dB:ratio=3:attack=10:release=200,aecho=0.8:0.5:35:0.12")


def run(cmd: list[str]) -> None:
    print("+", " ".join(shlex.quote(c) for c in cmd), flush=True)
    subprocess.run(cmd, check=True)


def dur(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return float(out.strip())


def lines() -> dict[str, tuple[str, str]]:
    rows = {}
    with open(HERE / "lines.tsv", encoding="utf-8") as f:
        for row in csv.reader((r for r in f if not r.startswith("#")), delimiter="\t"):
            if len(row) >= 4:
                rows[row[0]] = (row[2], row[3])
    return rows


def srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", type=Path, required=True)
    ap.add_argument("--desk", type=Path, help="the desk take (webm/mp4 of desk-demo.js); cut into D1-D4 when missing")
    ap.add_argument("--desk-code", type=Path, help="the staged-SMS desk take (desk-demo.js --stage-sms) for the "
                    "cuts marked \"code\" in DESK_CUTS (D4, D5)")
    ap.add_argument("--phone", type=Path, help="the phone inset PNG (default: <desk-code>.phone.png)")
    ap.add_argument("--shift-report", type=Path, help="a 1920x1080 PNG of the shift report for D5 (3 s)")
    ap.add_argument("--cut", choices=["full", "60"], default="full")
    ap.add_argument("--out", type=Path, default=HERE / "out")
    ap.add_argument("--name", default="audit-clue-noir-practice")
    ap.add_argument("--voice", default=VOICE, help="provider:voice, e.g. gradium:2rvLkgYrTjtRKncj or gemini:Charon "
                    "(a new voice regenerates every line into out/vo-<provider>-<voice>/)")
    ap.add_argument("--by-sentence", action="store_true",
                    help="one TTS request per sentence, pauses as silence between them (no <break> inside a request)")
    ap.add_argument("--json-config", default=None, help='Gradium json_config, e.g. \'{"padding_bonus": 1.0, "temp": 0.6}\'')
    ap.add_argument("--fx", action="store_true", help="apply VOICE_FX (off by default: the approved voice is used raw)")
    a = ap.parse_args()
    out, work = a.out, a.out / "work"
    work.mkdir(parents=True, exist_ok=True)
    texts = lines()
    beats = [b for b in BEATS if a.cut == "full" or b[0] in CUT60]
    name = a.name + ("-60s" if a.cut == "60" else "")

    # 1. narration: one wav per line (cached), trimmed of edge silence and sped up
    sys.path.insert(0, str(HERE))
    import json  # noqa: E402

    from tts import speak, speak_by_sentence  # noqa: E402

    if a.voice.split(":", 1)[1].startswith("vox_emb_"):  # a design candidate only works sentence by sentence
        a.by_sentence = True
        a.json_config = a.json_config or NARRATOR_CONFIG
    jc = json.loads(a.json_config) if a.json_config else None

    vo = {}
    for _, lid, _ in beats:
        if not lid:
            continue
        prov, vname = a.voice.split(":", 1)
        tag = (("-s" if a.by_sentence else "") + ("-" + "-".join(f"{k}{v}" for k, v in sorted(jc.items())) if jc else ""))
        vdir = out / f"vo-{prov}-{vname}{tag}"
        raw = vdir / f"{lid}.wav"
        if not raw.exists():
            if a.by_sentence:
                print("tts", lid, speak_by_sentence(texts[lid][0], raw, voice=vname, json_config=jc, speed=SPEED, gap=0.45, force=prov))
            elif prov == "gradium" and jc is not None:
                from tts import _gradium  # noqa: E402

                raw.parent.mkdir(parents=True, exist_ok=True)
                raw.write_bytes(_gradium(texts[lid][0], vname, SPEED, HERE / "out" / "tts-cache", json_config=jc))
            else:
                print("tts", lid, speak(texts[lid][0], raw, voice=vname, speed=SPEED, force=prov))
        fast = work / f"vo_{lid}.wav"
        run(["ffmpeg", "-v", "error", "-y", "-i", str(raw), "-af",
             "silenceremove=start_periods=1:start_threshold=-45dB,areverse,"
             f"silenceremove=start_periods=1:start_threshold=-45dB,areverse,atempo={TEMPO}"
             + ("," + VOICE_FX if a.fx else ""),
             "-ar", "48000", "-ac", "1", str(fast)])
        vo[lid] = fast

    # 1b. desk beats: frames cut from the desk take, and the shift report as a 3 s still
    phone = a.phone or (a.desk_code.with_name(a.desk_code.name + ".phone.png") if a.desk_code else None)
    for bid, (t0, t1, *take) in DESK_CUTS.items():
        d = a.frames / bid
        src = a.desk_code if take and a.desk_code else a.desk
        if src and not any(d.glob("f*.jpg")):
            d.mkdir(parents=True, exist_ok=True)
            crop = "crop={2}:{3}:{0}:{1},".format(*DESK_ZOOM[bid]) if bid in DESK_ZOOM else ""
            vf = f"[0:v]fps={FPS},{crop}scale=1920:1080:flags=lanczos[v]"
            extra = []
            if bid == PHONE[0] and phone and phone.exists():  # slide the notification in and out at the right edge
                _, at, stay, (px, py) = PHONE
                end, sl = at + stay, 0.3
                x = (f"if(lt(t,{at + sl}),1920-(1920-{px})*(t-{at})/{sl},"
                     f"if(lt(t,{end - sl}),{px},{px}+(1920-{px})*(t-{end - sl})/{sl}))")
                vf = vf.replace("[v]", "[v0]") + f";[v0][1:v]overlay=x='{x}':y={py}:enable='between(t,{at},{end})'[v]"
                extra = ["-i", str(phone)]
            run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t0}", "-to", f"{t1}", "-i", str(src), *extra,
                 "-filter_complex", vf, "-map", "[v]", "-q:v", "2", str(d / "f%05d.jpg")])
    d5 = a.frames / "D5"
    if a.shift_report and not any(d5.glob("f*.jpg")):
        d5.mkdir(parents=True, exist_ok=True)
        run(["ffmpeg", "-v", "error", "-y", "-loop", "1", "-i", str(a.shift_report), "-t", "3", "-vf",
             f"fps={FPS},scale=1920:1080", "-q:v", "2", str(d5 / "f%05d.jpg")])

    # 2. video: each beat's frames -> one clip; then the clips in order
    starts, t = {}, 0.0
    clips = []
    for bid, _, _ in beats:
        frames = sorted((a.frames / bid).glob("f*.jpg"))
        if not frames:
            raise SystemExit(f"no frames for {bid} in {a.frames}")
        clip = work / f"{bid}.mp4"
        length = len(frames) / FPS
        lid = dict((b, l) for b, l, _ in beats)[bid]
        off = dict((b, o) for b, _, o in beats)[bid]
        need = off + dur(vo[lid]) + 0.45 if lid else 0.0  # a line longer than its footage holds the last frame
        hold = max(0.0, need - length)
        if lid and need < length and bid not in NO_TRIM:  # footage longer than its line: cut the tail (keeps the full cut near two minutes)
            frames = frames[: max(int(need * FPS), 3 * FPS)]
            length = len(frames) / FPS
        # the frames to encode: the first ones (cut) and the last one repeated for the hold, as links in a work dir
        seq = work / "seq" / bid
        if seq.exists():
            for old in seq.iterdir():
                old.unlink()
        seq.mkdir(parents=True, exist_ok=True)
        chosen = frames + [frames[-1]] * int(round(hold * FPS))
        for i, f in enumerate(chosen, 1):
            (seq / f"f{i:05d}.jpg").symlink_to(f.resolve())
        run(["ffmpeg", "-v", "error", "-y", "-framerate", str(FPS), "-i", str(seq / "f%05d.jpg"),
             "-vf", "scale=1920:1080:flags=lanczos,format=yuv420p", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
             "-r", str(FPS), str(clip)])
        length = len(chosen) / FPS
        hold = 0.0
        starts[bid] = t
        t += length + hold
        clips.append(clip)
    total = t
    (work / "clips.txt").write_text("".join(f"file '{c.resolve()}'\n" for c in clips))
    video = work / f"{name}_video.mp4"
    run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(work / "clips.txt"), "-c", "copy",
         str(video)])

    # 3. subtitles (burned in) at the narration's times, split into two-line cues of at most ~84 characters
    cues, n = [], 0
    timed = []
    for bid, lid, off in beats:
        if not lid:
            continue
        start, length = starts[bid] + off, dur(vo[lid])
        sentences = re.split(r"(?<=[.!?:\"])\s+(?=[A-Z0-9$\"])", texts[lid][1])
        chunks, cur = [], ""
        for sen in sentences:  # whole sentences per cue, at most ~84 characters (a long sentence gets its own cue)
            if cur and len(cur) + len(sen) + 1 > 84:
                chunks.append(cur)
                cur = sen
            else:
                cur = f"{cur} {sen}".strip()
        chunks.append(cur)
        total_chars = sum(len(c) for c in chunks)
        s0 = start
        for c in chunks:
            e = s0 + length * len(c) / total_chars
            timed.append([s0, e, c])
            s0 = e
    for i, (s0, e, c) in enumerate(timed):
        nxt = timed[i + 1][0] if i + 1 < len(timed) else e + 1.0
        e = min(e + 0.3, nxt - 0.05)  # linger a little, never into the next cue
        n += 1
        cues.append(f"{n}\n{srt_time(s0)} --> {srt_time(e)}\n{c}\n")
    srt = out / f"{name}.srt"
    srt.write_text("\n".join(cues), encoding="utf-8")

    # 4. sound: rain (filtered noise), the Lyria bed (or a synthesised bass), the stamp thud; music ducked under voice
    stamp_t = starts[STAMP_BEAT] + STAMP_AT + 0.15
    silence_from = starts[STAMP_BEAT] + SILENCE_FROM
    bed = HERE / "out" / "gen" / "jazz2.1.mp3"
    inputs = ["-f", "lavfi", "-t", f"{total:.2f}", "-i", "anoisesrc=color=pink:amplitude=0.5:seed=11",
              "-f", "lavfi", "-t", "0.5", "-i", "anoisesrc=color=brown:amplitude=1:seed=3"]
    if bed.exists():
        inputs += ["-stream_loop", "-1", "-i", str(bed)]
    else:  # plain but ours: a slow minor bass figure from sine tones
        notes = [55.0, 65.41, 73.42, 61.74]
        expr = "+".join(f"0.5*sin(2*PI*{f}*t)*exp(-3*mod(t-{i},4))*between(mod(t,4),{i},{i}+0.9)" for i, f in enumerate(notes))
        inputs += ["-f", "lavfi", "-t", f"{total:.2f}", "-i", f"aevalsrc='{expr}':s=48000"]
    vo_inputs = []
    for bid, lid, off in beats:
        if lid:
            vo_inputs += ["-i", str(vo[lid])]
    fc = []
    # rain: louder on the opening and the end card
    b1_end = starts.get("B02", 7.0)
    end_card = starts["B15"]
    fc.append(f"[0:a]highpass=f=900,lowpass=f=7000,volume='if(lt(t,{b1_end:.2f}),0.32,if(gt(t,{end_card:.2f}),0.26,0.10))':eval=frame,"
              f"afade=t=in:d=1.5,aformat=sample_rates=48000:channel_layouts=stereo[rain]")
    # stamp: a short low thud, then silence
    fc.append(f"[1:a]lowpass=f=160,afade=t=out:st=0.03:d=0.35,volume=6,adelay={int(stamp_t * 1000)}|{int(stamp_t * 1000)},"
              f"aformat=sample_rates=48000:channel_layouts=stereo[thud]")
    # music: from the run bar on, out before the three seconds of silence, back softly on the end card
    m_in = starts.get("B02", 0)
    fc.append(f"[2:a]aformat=sample_rates=48000:channel_layouts=stereo,atrim=0:{total:.2f},asetpts=PTS-STARTPTS,"
              f"volume='if(lt(t,{m_in:.2f}),0,if(lt(t,{silence_from - 1.2:.2f}),0.44,if(lt(t,{end_card + 0.3:.2f}),0,0.32)))':eval=frame[music0]")
    labels = []
    k = 3
    for bid, lid, off in beats:
        if not lid:
            continue
        ms = int((starts[bid] + off) * 1000)
        fc.append(f"[{k}:a]adelay={ms}|{ms},aformat=sample_rates=48000:channel_layouts=stereo,volume=1.6[v{k}]")
        labels.append(f"[v{k}]")
        k += 1
    fc.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0,apad=whole_dur={total:.2f}[voice]")
    fc.append("[voice]asplit=2[voice_a][voice_key]")
    fc.append("[music0][voice_key]sidechaincompress=threshold=0.03:ratio=8:attack=30:release=600[music]")
    fc.append(f"[voice_a][music][rain][thud]amix=inputs=4:normalize=0:duration=first,atrim=0:{total:.2f},"
              "loudnorm=I=-13:TP=-1.5:LRA=11,alimiter=limit=0.89:level=false[mix]")
    audio = work / f"{name}.wav"
    run(["ffmpeg", "-v", "error", "-y", *inputs, *vo_inputs, "-filter_complex", ";".join(fc), "-map", "[mix]",
         "-ar", "48000", str(audio)])

    # 5. mux, burn the subtitles (a box under the text, low on the frame), and a 720p copy
    style = ("FontName=Liberation Serif,FontSize=13,PrimaryColour=&H00E8F0F4,OutlineColour=&H50000000,"
             "BackColour=&H40000000,BorderStyle=3,Outline=6,Shadow=0,MarginV=14,Alignment=2")
    final = out / f"{name}.mp4"
    run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-i", str(audio), "-vf",
         f"subtitles={srt}:force_style='{style}'", "-c:v", "libx264", "-preset", "medium", "-crf", "19",
         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-shortest", str(final)])
    run(["ffmpeg", "-v", "error", "-y", "-i", str(final), "-vf", "scale=1280:720:flags=lanczos", "-c:v", "libx264",
         "-preset", "medium", "-crf", "21", "-c:a", "copy", "-movflags", "+faststart", str(out / f"{name}-720p.mp4")])
    print(f"{final} {total:.1f}s; beats start at " + ", ".join(f"{b} {s:.1f}" for b, s in starts.items()))


if __name__ == "__main__":
    main()
