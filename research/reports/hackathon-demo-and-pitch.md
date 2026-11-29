# Hackathon demo and pitch

*Written by gemini-4-neon from 30 Tavily results for 6 queries, 2026-11-29 02:51 UTC. Not checked by a human: follow the source links before relying on a claim.*

### 1. Five Findings That Matter Most (and What to Do Now)

**1. Judges decide in the first 30 seconds and credit only what reaches the screen.**
Judges see 30–100 demos a day, form an opinion in 30 seconds, and rarely inspect code—anything unseen scores nothing [1][14][26][29][30]. Team intros, generic quotes, or two minutes of slides lose attention [2][6].
- *Do now:* Assign one teammate to own the pitch, deck, and 2-minute trailer while others finish building [14][30]. Open with one named user and urgent problem moment, then run one end-to-end demo path instead of every feature [1][14][27][28]. Keep slides to one idea each and one architecture slide max, matching your document-and-stamp palette [2][5][28]. Make the under-2-minute trailer an app demo, not slides, and polish your thumbnail, title, and README [4][5][14].

**2. Show the human-in-the-loop pause, handoff screen, and resume live.**
The reliable test of human-in-the-loop AI is a live mid-workflow escalation showing what the human sees at transfer—history, structured data, workflow state, and escalation reason—not a description [16]. Demos should show the agent pausing on a risky action, waiting for approval, resuming, and streaming completion to the UI [17][18][19][20].
- *Do now:* Center your 60–90 second demo on the Vonage SMS approval [1][2]. Pause the agent live before an accusation so the board displays the evidence chain, workflow state, stated document-request reason, and cleared suspects; enter the SMS code and show the accusation complete on screen [16][17][20].

**3. Confirm the demo path before finishing the UI restyle, and layer fallbacks.**
Polishing high-fidelity UI before confirming the flow is a common trap [11]. Uncached live API calls break demos mid-pitch, and freezing on crashes draws penalties [11][14][15].
- *Do now:* Verify your single audit-to-SMS flow before finishing the document-and-stamp restyle [1][11]. Cache real responses for upstream APIs (Gemini, Tavily, ClickHouse, Vonage) and add a hardcoded fallback end-state [14][15]. Record two backup captures of the core flow, partner integrations, and technical proof, plus slide screenshots [11][12][14]. If live fails, switch immediately to the backup video without apologizing and narrate [2][11][12].

**4. Name a concrete saving, scope synthetic data honestly, and prepare for Q&A.**
Vague impact claims without a user or number score poorly, and teams stumble in Q&A when they cannot explain AI-written code [14][27]. General data guides also note synthetic demos do not prove real-world AI quality and need explicit scope and validation context [22][23].
- *Do now:* Read Audit Clue and partner rubrics separately from the prompt—rubrics govern scoring [1][29]. State a named user and concrete time or cost saved [27], and clarify that results come from a synthetic ledger in a prototype scope [22][23]. Move unbuilt ideas to "What's Next" instead of building tonight [9]. Prepare three hard Q&A answers and say plainly when you do not know [1][6][27].

**5. Strong builds lose to lopsided effort, feature overload, and skipped rehearsal.**
Strong teams lose by coding until the last ten minutes, crowding slides with code or diagrams, showing too many features, running overtime, or skipping rehearsal [2][11][28][30].
- *Do now:* Freeze the codebase early, submit 30+ minutes before deadline, and rehearse out loud, timed to 3 minutes, on the actual demo machine and network [1][2][13][14].

### 2. Short Action Checklist
- Assign one pitch/trailer owner; check multi-speaker rules [12][14][30].
- Lock the single audit-to-SMS path before finishing the document-and-stamp UI [1][11].
- Show evidence, workflow state, escalation reason, SMS pause, and completion live [16][17][20].
- Cache upstream API responses and build a hardcoded fallback end-state [14][15].
- Record an under-2-minute app-demo trailer plus a backup video with core flow and partner integrations [4][5][12][14].
- Match slides to the board's palette: one idea/slide, one architecture slide max, unbuilt features on "What's Next" [2][5][9][28].
- Check rubrics; align named user, concrete saving, honest synthetic scope, and three Q&A answers [1][22][23][27][29].
- Freeze early, submit 30+ minutes early, and run timed rehearsals on the demo machine/network [1][2][13][14].

### 3. Disagreements, Uncertainties, and Gaps
- **Problem vs. demo split:** [1][2] allocate 30s to the problem and 60–90s to the demo; [27][29] advise roughly a third (~60s) on the problem.
- **Freeze and rehearsals:** Freeze timing spans 6 hours early [13], 1 hour before presenting [1], and 30 minutes before submission [14]; rehearsals range from once [5] to three [1] or five times [2].
- **Pitch vs. code weight:** [14][26][29][30] say demo and pitch outweigh code; organizer guide [12] warns presentation should not replace technical evaluation.
- **Speakers:** [7] recommends multiple speakers; [14][30] stress one pitch owner; [12] notes organizers set the rule.
- **Gaps not covered by results:**
  - *First 20 seconds:* Results discuss the first 30 seconds [14][26][29] or "a few seconds" [6], not 20 seconds.
  - *Presenting numbers honestly:* No hackathon judge or organizer guide covers presenting accuracy metrics or synthetic-ledger numbers honestly in 3 minutes; synthetic-data and fake-metric caveats come from general data articles [22][23] and a VC tool page [21].
  - *Judges' write-ups:* Almost all results are hackathon blogs, organizer guides, or vendor docs rather than first-hand judge write-ups [1]–[30].
  - *Five partner prizes:* Beyond showing required integrations in backup videos [12] and checking rubrics [29], results do not explain fitting five partner tools into 3 minutes without losing narrative focus [28].

## Queries

- hackathon judges organizers guide winning pitch live demo structure
- hackathon pitch opening hook capture judges attention immediately
- handling live demo failure fallback strategy hackathon presentation
- how to demo AI agent human in the loop workflow
- presenting metrics honestly synthetic data AI demo pitch
- why strong hackathon projects lose judging common pitch mistakes

## Sources

1. [How To Win A Hackathon: 5 Steps From An Idea To A Great Demo](https://angelhack.com/blog/5-steps-from-idea-to-hackathon-winning-app)
2. [The Art of the Hackathon Pitch: Convince Judges in 3 Minutes | hackbriven Blog](https://hackbriven.com/blogs/art-of-hackathon-pitching)
3. [Hackathon planning kit](https://hackathon-planning-kit.org)
4. [Judging Plan | Hackathon Organizer Guide](https://guide.mlh.com/general-information/judging-and-submissions/judging-plan)
5. [Pitching | HackUTD Tech Guide](https://guide.hackutd.co/Workshops/Pitching)
6. [How to Build a Hackathon Pitch Deck That Judges Remember](https://www.inknarrates.com/post/hackathon-pitch-deck)
7. [How to Create a Winning Hackathon Pitch in 5 Steps | Education](https://vocal.media/education/how-to-create-a-winning-hackathon-pitch-in-5-steps)
8. [Hackathon Success: How to Create a Winning Hackathon Pitch](https://medium.com/@techFiesta/hackathon-success-how-to-create-a-winning-hackathon-pitch-6121a20b0202)
9. [Medium](https://levelup.gitconnected.com/how-to-win-a-hackathon-ee740c6d47db)
10. [Pitching | HackUTD Tech Guide](https://guide.hackutd.co/Workshops/Pitching)
11. [Prototyping 101 for Hackathons: Build Your Winning MVP Fast with Low/No Code & Vibe Coding - 1337 Ventures](https://1337.ventures/prototyping-101-for-hackathons-build-your-winning-mvp-fast-with-low-no-code-vibe-coding)
12. [Web3 Hackathon Demo Day Guide for Organizers | Rise In](https://www.risein.com/guide/hackathon-demo-day)
13. [Hackathons for High School Students | Which Ones Accept You and What To Do After](https://learn.modernagecoders.com/hackathons-for-high-school-students)
14. [How to win an AI Hackathon in 2026 (Full Guide)](https://www.masaischool.com/blog/how-to-win-an-ai-hackathon-in-2026-full-guide)
15. [How to Win a Hackathon](https://www.xrpl-commons.org/newsroom/how-to-win-a-hackathon)
16. [What Is Human-in-the-Loop AI? A Practical Guide](https://quickblox.com/answers/human-in-the-loop-ai)
17. [Human-in-the-loop AI agent | AI Cookbook | Temporal Documentation](https://docs.temporal.io/ai/cookbook/human-in-the-loop-python)
18. [Human-in-the-Loop (HITL) in Agentic Workflows: From Definition to Walkthrough Demo and Use Cases — Orkes](https://orkes.io/blog/human-in-the-loop)
19. [Human-in-the-Loop (HITL) for AI Agents: Patterns and Best Practices](https://www.youtube.com/watch?v=YCFGjLjNOyw)
20. [How to Build Human-in-the-Loop for AI Agents (Practical Guide)](https://www.youtube.com/watch?v=7GOxUgVTz3s)
21. [The New SaaStr.ai VC Pitch Deck Review Tool: Know Exactly What Investors Will Think of Your Pitch. Before You Pitch. | SaaStrAI](https://www.saastr.com/the-new-saastr-ai-vc-pitch-deck-review-tool-know-exactly-what-investors-will-think-of-your-pitch-before-you-pitch)
22. [Synthetic Data for AI Training: Use Cases and Risks [2026]](https://atlan.com/know/ai-agent/data-for-ai/synthetic-data-for-ai-training)
23. [You can't build trustworthy AI on top of untrustworthy data - Dovetail](https://dovetail.com/blog/you-cant-build-trustworthy-ai-on-untrustworthy-data)
24. [Synthetic Data for Training: When It Helps and When It Quietly ...](https://www.meritshot.com/blog/ds-synthetic-data-training)
25. [MOSTLY AI's Demo Version Now Publicly Available! - MOSTLY AI powered by Syntho](https://mostly.ai/blog/mostly-generate-demo-version-now-publicly-available)
26. [How to Win a Hackathon: Preparation, Team, Build & Pitch](https://ainna.ai/resources/faq/winning-hackathon-guide)
27. [How to Win a Hackathon: What Judges Actually Score, and What Teams Get Wrong](https://brabble.ai/blog/how-to-win-a-hackathon)
28. [How to Make a Presentation for a Hackathon](https://slidemodel.com/hackathon-presentation)
29. [How to Win Hackathons: 10 Tips for Developers](https://www.hackerearth.com/blog/10-tips-win-hackathon)
30. [How to win your first hackathon in 2026, when AI writes the code](https://socia.ae/blog/how-to-win-your-first-hackathon)
