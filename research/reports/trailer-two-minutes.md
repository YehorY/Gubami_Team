# Trailer two minutes

*Written by gemini-4-neon from 30 Tavily results for 6 queries, 2026-11-29 02:50 UTC. Not checked by a human: follow the source links before relying on a claim.*

### 1. Five Findings That Matter Most

**1. Lead with one real end-to-end flow—judges remember the working moment.**
Judges watch dozens of demos and remember when a real input produces a visible result in under a minute, not a stack slide [1, 6, 9]. Show something working within 60–90 seconds in one flow instead of touring features [8]. Skip logos, logins, bios, code editors, terminals, and half-built features [4, 6].
*What to do:* No single source gives a 2-minute web-app trailer shot list; combine the 60s startup [2], 2–3m hackathon [1, 6], and 2m trailer [12] timelines around one synthetic-ledger run on our board:
- **0:00–0:15 Hook:** Strongest board shot + one-line pain/outcome, no logo [2, 6, 12].
- **0:15–0:30 Setup:** One-sentence description of what it does; real ledger input appears [4, 6, 7].
- **0:30–1:30 Core Flow:** Agent flags suspects, requests documents with reasons, builds evidence chains, clears innocent people, and triggers Vonage SMS approval to stamp an accusation [6, 8, 9]. Hold each result long enough to read [14].
- **1:30–1:45 Impact & Stack:** Compact card with impact plus Gemini, ClickHouse, Vonage, Tavily, and Aikido [1, 6, 7].
- **1:45–2:00 Close:** Product name, four-person credits, then stop [1, 6, 14].

**2. Captions and title cards can replace voiceover if kept brief and unobstructed.**
Voiceover is optional; many launch videos use only music, title cards, and callouts, which also work muted [11, 13, 14]. Keep text to 15 words maximum on screen, use at most one callout per key step (readable in 1–2 seconds), and place text off UI controls and results [2, 14]. Write title cards last to fill gaps, use 1-second beats of black so key moments land, and clear music rights for public use [12].
*What to do:* Style cards in our document-and-stamp brand colors [2], verify legibility on phone-sized screens [14], write cards after locking cuts [12], and add a calm, rights-cleared music bed [12, 13].

**3. Pre-fill data, cut dead time, and keep the trailer as your live backup.**
Fake placeholder data ("Test User 123") looks amateur [2], slow calls stall demos [8], and venue networks fail [9]. State clearly when data or outputs are simulated [4, 8]. Speed-ramp boring clicks (2×), hide the cursor unless needed, and cut extra navigation [2, 4].
*What to do:* Pre-fill ledger inputs, mock slow calls where needed (disclosing this honestly) [4, 8], and keep the rendered MP4 ready as our live-demo crash backup [6, 9].

**4. Record native 1080p MKV in OBS and edit on local SSD in Kdenlive or Shotcut.**
Match OBS Base and Output resolution to 1920×1080 (avoid downscaling; use Lanczos if scaling; 1280×720 breaks web dashboards) at 30 or 60 fps [16, 17, 18]. Record `mkv` (safer than `mp4`) using `x264` CRF 18–23 (`veryfast`–`medium`) or GPU `NVENC`/`VA-API` CQP 18–23; hold Alt + drag edges to crop browser chrome [16]. Edit in Kdenlive (`apt` or upstream Flatpak/AppImage; run config wizard first) or Shotcut (AppImage/package; edits directly from disk without mandatory import) [21, 22, 23].
*What to do:* Run OBS Auto-Configuration and test-record first [19]. Store clips on SSD, match project FPS, enable proxies and close browsers if previews stutter, and test-export 30–60s first [22]. Install `ubuntu-restricted-extras` on Ubuntu if MP4/H.264 playback fails [20].

**5. Keep an ffmpeg-only fallback for X11 capture and lossless rough cuts.**
If GUI editors freeze, ffmpeg handles X11 capture and lossless edits [26, 28, 29]:
- Record X11 + PulseAudio (adjust display size): `ffmpeg -video_size 1440x900 -framerate 25 -f x11grab -i :0.0 -f pulse -ac 2 -i default output.mp4` (or `.mkv`) [28].
- Trim (`-ss` after `-i` for accuracy): `ffmpeg -i in.mp4 -ss 10 -t 5 -c copy out.mp4` [26].
- Crop: `ffmpeg -i in.mp4 -filter:v "crop=640:640:900:50" out.mp4` [26].
- Mute audio: `ffmpeg -i in.mp4 -an -c:v copy out.mp4` [26].
- Join identical-codec clips using the concat demuxer file list (wrong concat methods corrupt output) [26, 27].
*What to do:* Capture every take with identical settings so lossless concatenation works [26].

---

### 2. Checklist
- [ ] Pre-fill one realistic ledger flow; exclude logins, IDE, and terminal [2, 4, 6, 8].
- [ ] Confirm OBS settings: 1920×1080, 30/60 fps, MKV, cropped window, test clip [16, 17, 19].
- [ ] Cut to <=2 min; speed-ramp waits (2×); hold results long enough to read [1, 2, 14].
- [ ] Add cards last (<=15 words, off controls, exact product/partner spellings) + cleared music [2, 12, 14].
- [ ] Export 30–60s test, check phone-screen legibility, render MP4, back up project [14, 15, 22].

---

### 3. Disagreements and Uncertainties
- **Voice vs. silent:** Hackathon guides assume narration with a good mic [1, 3, 7]; SaaS/screenshot guides say captions and music can replace voice [11, 13, 14].
- **Tech stack:** Some advise naming the stack/AI model [6, 7]; another says judges remember the working demo, not stack slides [9].
- **Tease vs. proof:** Documentary trailers cut resolution to sell a question [12]; demos must prove a result end-to-end [6, 8, 14].
- **Pacing and capture:** Fast cuts and 2× ramps [2] contrast with deliberate pauses [1, 3, 12]; 1080p/60fps [16, 17] contrasts with 720p [18] or 25fps capture [28].
- **Gaps not covered in the sources:** Final render export settings (bitrates, codecs, loudness) for Kdenlive, Shotcut, or ffmpeg; exact ffmpeg concat-demuxer syntax; Wayland capture commands (omitted in [29]); ffmpeg title-card/caption commands; step-by-step Kdenlive/Shotcut title workflows; and where to source rights-cleared music.

## Queries

- startup hackathon product demo video structure pacing shot list
- hackathon demo video best practices common mistakes judges remember
- software product trailer without voiceover title cards captions music
- screen recording web app linux OBS studio crisp export settings
- quick software demo video editing linux kdenlive shotcut tutorial
- ffmpeg linux screen record trim title cards concatenate video

## Sources

1. [Hackathon-Starter-Pack-Complete-Guide-Roadmap/25-online-hackathon/README.md at main · udaysharmadev/Hackathon-Starter-Pack-Complete-Guide-Roadmap · GitHub](https://github.com/udaysharmadev/Hackathon-Starter-Pack-Complete-Guide-Roadmap/blob/main/25-online-hackathon/README.md)
2. [Startup Product Demo Video: Lead With the Problem, Not the Feature (2026) | Flowjam](https://www.flowjam.com/blog/startup-product-demo-video)
3. [How to Make a Presentation for a Hackathon](https://slidemodel.com/hackathon-presentation)
4. [Best Practices for YC Product Demo Video: What to Show and What to Skip](https://www.whatastory.agency/blog/yc-product-demo-video-best-practices)
5. [Product Demo Videos on YouTube: Best Practices | Video Caddy](https://www.videocaddy.com/blog/making-a-powerful-product-demo-video-for-youtube)
6. [Hackathon Demo and Presentation Tips: How to Pitch in 3 Minutes and Win - Reskilll Blogs](https://reskilll.com/blogs/hackathon-demo-presentation-tips-pitch-3-minutes-win-2026)
7. [6 Tips for making a winning hackathon demo video](https://info.devpost.com/blog/6-tips-for-making-a-hackathon-demo-video)
8. [How to Win a Hackathon: Notes From the Judging Table - The JetBrains Blog](https://blog.jetbrains.com/ai/2026/06/how-to-win-a-hackathon-notes-from-the-judging-table)
9. [12 Hackathon Project Ideas You Can Demo in 48 Hours](https://www.questera.ai/blogs/hackathon-project-ideas)
10. [How to Give a Killer Pitch or Hackathon Demo · GitHub](https://gist.github.com/dabit3/caef5eee4753dd7d23767bc31e70da28)
11. [SaaS Product Launch Video Examples in 2026 (Timed by the ...](https://demosmith.ai/blog/saas-product-launch-video-examples)
12. [How to Make a Documentary Trailer: Lines, Structure and a Music Build | Eddie AI](https://www.heyeddie.ai/how-to/make-a-documentary-trailer)
13. [How Do You Make a Product Demo Video When You Only Have Screenshots? — Biteable](https://biteable.com/blog/product-demo-video-from-screenshots)
14. [How to Make a Product Demo Video, Step by Step - ChatCut](https://chatcut.io/blog/how-to-make-a-product-demo-video)
15. [AI Product Demo Video Generator for SaaS & Products | DeepReel](https://deepreel.com/usecases/ai-product-demo-video)
16. [How to Record Screen on Ubuntu with OBS Studio](https://oneuptime.com/blog/post/2026-03-02-how-to-record-screen-on-ubuntu-with-obs-studio/view)
17. [Best OBS Settings for High Quality Gameplay Recording - obs-studio](https://salivity.github.io/obs-studio/article/best-obs-settings-for-high-quality-gameplay-recording)
18. [My settings for screencast recording in OBS - Development - TheForeman](https://community.theforeman.org/t/my-settings-for-screencast-recording-in-obs/21925)
19. [How to Capture Your Screen in Linux with OBS Studio](https://www.howtogeek.com/how-to-capture-your-screen-in-linux-with-obs-studio)
20. [OBS Studio Export Settings](https://www.youtube.com/watch?v=Q8HuKmcLq2E)
21. [Shotcut Video Editor - Tutorial for Beginners in 11 MINUTES!  [ UPDATED ]](https://www.youtube.com/watch?v=ehysOpY-lj0)
22. [Linux Video Editor Guide: Pick Kdenlive, Shotcut, or Resolve](https://www.wps.com/blog/linux-video-editor-kdenlive-shotcut-guide)
23. [Kdenlive Tutorial for Beginners](https://www.youtube.com/watch?v=YnSE9qgGui4)
24. [V is for Video Editing with Shotcut (Shallow Thoughts)](https://shallowsky.com/blog/linux/video-editing-shotcut.html)
25. [KdenLive video editor for linux Mint & Ubuntu etc tutorial](https://www.youtube.com/watch?v=VYRsnTxEafM)
26. [How to use FFmpeg: Installation, commands & examples — Shotstack](https://shotstack.io/learn/how-to-use-ffmpeg)
27. [Merge Videos with FFmpeg: Concat Demuxer, Filter & Protocol](https://www.ffmpeg-micro.com/blog/ffmpeg-concat-merge-videos)
28. [[SOLVED] Using ffmpeg to record desktop - Linux Mint Forums](https://forums.linuxmint.com/viewtopic.php?t=276253)
29. [Simple video recording and editing with ffmpeg on Linux](https://www.youtube.com/watch?v=7yHYH7I4o9s)
30. [ffmpeg Video Editing Hacks — ieg archive](https://programmador.com/blog/2024/ffmpeg-video-editing-hacks)
