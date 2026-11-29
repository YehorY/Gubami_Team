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
import shlex
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FPS = 30
TEMPO = 1.1  # narration sped up 10 % (pitch kept): keeps the full cut near two minutes

# beat, line spoken in it, offset of the line inside the beat (s). Beat lengths come from the recorded frames.
BEATS = [
    ("B01", "L01", 0.8), ("B02", "L02", 0.3), ("B03", "L03", 0.2), ("B04", "L04", 0.3), ("B05", "L05", 0.5),
    ("B06", "L06", 0.4), ("B07", "L07", 0.3), ("B08", "L08", 0.4), ("B09", "L09", 0.3), ("B10", "L10", 0.3),
    ("B11", "L11", 0.3), ("B12", "L12", 0.2), ("B13", "L13", 0.2), ("B14", None, 0.0), ("B15", "L14", 0.6),
]
CUT60 = ["B01", "B05", "B07", "B10", "B11", "B13", "B14", "B15"]
STAMP_AT = 2.55  # seconds into B14: the Authorize click; the stamp lands ~0.2 s later
VOICE = "gradium:2rvLkgYrTjtRKncj"  # Gradium "Warren" (see out/voice_audition/README.txt)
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
    ap.add_argument("--cut", choices=["full", "60"], default="full")
    ap.add_argument("--out", type=Path, default=HERE / "out")
    ap.add_argument("--name", default="audit-clue-noir-practice")
    ap.add_argument("--voice", default=VOICE, help="provider:voice, e.g. gradium:2rvLkgYrTjtRKncj or gemini:Charon "
                    "(a new voice regenerates every line into out/vo-<provider>-<voice>/)")
    ap.add_argument("--no-fx", action="store_true", help="use the narration as generated, without VOICE_FX")
    a = ap.parse_args()
    out, work = a.out, a.out / "work"
    work.mkdir(parents=True, exist_ok=True)
    texts = lines()
    beats = [b for b in BEATS if a.cut == "full" or b[0] in CUT60]
    name = a.name + ("-60s" if a.cut == "60" else "")

    # 1. narration: one wav per line (cached), trimmed of edge silence and sped up
    sys.path.insert(0, str(HERE))
    from tts import speak  # noqa: E402

    vo = {}
    for _, lid, _ in beats:
        if not lid:
            continue
        prov, vname = a.voice.split(":", 1)
        vdir = out / "vo" if a.voice == VOICE else out / f"vo-{prov}-{vname}"
        raw = vdir / f"{lid}.wav"
        if not raw.exists():
            print("tts", lid, speak(texts[lid][0], raw, voice=vname, speed=SPEED, force=prov))
        fast = work / f"vo_{lid}.wav"
        run(["ffmpeg", "-v", "error", "-y", "-i", str(raw), "-af",
             "silenceremove=start_periods=1:start_threshold=-45dB,areverse,"
             f"silenceremove=start_periods=1:start_threshold=-45dB,areverse,atempo={TEMPO}"
             + ("" if a.no_fx else "," + VOICE_FX),
             "-ar", "48000", "-ac", "1", str(fast)])
        vo[lid] = fast

    # 2. video: each beat's frames -> one clip; then the clips in order
    starts, t = {}, 0.0
    clips = []
    for bid, _, _ in beats:
        frames = sorted((a.frames / bid).glob("f*.jpg"))
        if not frames:
            raise SystemExit(f"no frames for {bid} in {a.frames}")
        clip = work / f"{bid}.mp4"
        run(["ffmpeg", "-v", "error", "-y", "-framerate", str(FPS), "-i", str(a.frames / bid / "f%05d.jpg"),
             "-vf", "scale=1920:1080:flags=lanczos,format=yuv420p", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
             "-r", str(FPS), str(clip)])
        starts[bid] = t
        t += len(frames) / FPS
        clips.append(clip)
    total = t
    (work / "clips.txt").write_text("".join(f"file '{c.resolve()}'\n" for c in clips))
    video = work / f"{name}_video.mp4"
    run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(work / "clips.txt"), "-c", "copy",
         str(video)])

    # 3. subtitles (burned in) at the narration's times, split into two-line cues of at most ~84 characters
    cues, n = [], 0
    for bid, lid, off in beats:
        if not lid:
            continue
        start, length = starts[bid] + off, dur(vo[lid])
        words = texts[lid][1].split()
        chunks, cur = [], ""
        for w in words:
            if len(cur) + len(w) + 1 > 84 and cur:
                chunks.append(cur)
                cur = w
            else:
                cur = f"{cur} {w}".strip()
        chunks.append(cur)
        total_chars = sum(len(c) for c in chunks)
        s = start
        for c in chunks:
            e = s + length * len(c) / total_chars
            n += 1
            cues.append(f"{n}\n{srt_time(s)} --> {srt_time(e + 0.25)}\n{c}\n")
            s = e
    srt = out / f"{name}.srt"
    srt.write_text("\n".join(cues), encoding="utf-8")

    # 4. sound: rain (filtered noise), the Lyria bed (or a synthesised bass), the stamp thud; music ducked under voice
    stamp_t = starts["B14"] + STAMP_AT + 0.15
    silence_from = starts["B14"]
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
              f"volume='if(lt(t,{m_in:.2f}),0,if(lt(t,{silence_from - 1.2:.2f}),0.55,if(lt(t,{end_card + 0.3:.2f}),0,0.4)))':eval=frame[music0]")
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
              "loudnorm=I=-14:TP=-1.5:LRA=11[mix]")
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
