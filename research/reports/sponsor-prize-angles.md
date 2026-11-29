# Sponsor prize angles

*Written by gemini-4-neon from 25 Tavily results for 5 queries, 2026-11-29 02:53 UTC. Not checked by a human: follow the source links before relying on a claim.*

### 1. Five Findings That Matter Most (and What to Do)

**1. Sponsor judges score separately and will not hunt through your code for proof [22][23].**
Sponsors evaluate their own challenges apart from main prizes [23] and require explicit proof of eligibility; naming your concrete tech stack also builds judge credibility [22].
*What to do:* Add a dedicated subsection in your submission description and README [3][22] for each sponsor stating which tool you used, what it enabled, and why it is essential, backed by screenshots, code snippets, or docs [22]. Make your working demo link public without a login or paywall, alongside a public repository link [2].

**2. Gemini judging weights working technical execution heavily and looks for central, autonomous model use [1][2][3][4].**
Gemini rubrics weight technical execution up to 40% [2] and require explaining which Gemini/Google Cloud products and LLMs are used and how [1][2]. Google Cloud judges distinguish autonomous agents from chatbots with memory [3] and ask for evidence of live AI execution: agent execution logs, API usage records, dashboard screenshots, architecture diagrams, and what humans do versus AI [3][4].
*What to do:* Write a ~200-word Gemini integration summary detailing which Gemini features are central [2]. In your live demo and 2-minute trailer, show Gemini executing autonomous decisions, surface execution logs or API usage records, and explicitly separate AI actions from human approvals [3][4].

**3. Tavily prizes target live, dynamic web discovery and extraction inside agent tool loops [12][13][14][15].**
Tavily challenges require Tavily API or Tavily MCP [12] and position Tavily as keeping agents current with live search instead of stale static RAG [13]. A showcased AI Tinkerers app invoked Tavily dynamically via tool calls (not fixed prompts) to retrieve titles, snippets, URLs, and extracted content, then displayed "Why this matters" context in the UI [15].
*What to do:* Trigger Tavily API or MCP dynamically inside the agent's tool loop [12][15], and render returned URLs, snippets, extracted content, and why each item matters on your board [15].

**4. Live Vonage SMS signals production-readiness and should be wired after core logic works [6][7][10].**
Communication APIs typically take 15–30 minutes to implement yet create disproportionate demo impact because real texts feel tangible to judges; the cited guide recommends adding them after core functionality works and before UI polish [6]. Vonage Verify v2 SMS uses `JWT`, `VONAGE_APPLICATION_ID`, private key path, `BRAND_NAME`, and `TO_NUMBER` [7]. Past hackathon entries include SMS-delivered product decisions and a WhatsApp security-key winner [10].
*What to do:* Stabilize the working end-to-end audit flow before finishing your document-and-stamp restyle [6][21], then trigger a live Verify v2 SMS using your `BRAND_NAME` [7] so judges see a real phone receive the accusation approval code [6].

**5. Aikido's public focus is unified, low-noise code/dependency/secret scanning and AutoFix remediation [16][17][18][19][20].**
Its docs and reviews highlight SAST in IDE/CI [18], SCA for CVEs and malicious npm/PyPI packages with EPSS/KEV prioritization [16][19], live secret detection [19], SCA false-positive elimination [16], 95% alert-noise reduction via AutoTriage [20], AutoFix PRs [17], and Zen runtime/LLM monitoring [20].
*What to do:* Run Aikido SAST, SCA, and secret detection on your repository [16][18][19], then include screenshots of the scan dashboard, AutoTriage/filtered findings, and an AutoFix PR in your submission proof [17][20][22].

### 2. Short Checklist (Next Hours)

- Complete a working end-to-end investigation run before UI polish; judges score how much works versus what is faked [6][21][23].
- Test live Vonage Verify v2 SMS approval with your configured `BRAND_NAME` and a real phone [6][7].
- Expose Gemini execution logs, API usage records, an architecture diagram, and the human-vs.-AI split [3][4].
- Confirm Tavily API or MCP runs via dynamic agent tool calls and renders URLs, snippets, and extracted content [12][15].
- Run Aikido SAST, SCA, and secret scans; save dashboard screenshots and any AutoFix PR [16][17][19][22].
- Write explicit per-sponsor submission sections (~200 words for Gemini [2]) with screenshots/snippets and verify public links require no login [2][22].
- Cut the 2-minute trailer around working execution and explain how to use the app in 1–2 sentences [5][21][25].

### 3. Disagreements and Uncertainties

- **Completeness vs. concept:** General and Gemini rubrics weight working technical execution heavily (25%–40%) and sometimes require production/revenue proof [2][4][21][23], whereas other sponsor challenges state a production-ready app is unnecessary and judge clarity, creativity, and fun [24].
- **Demo length:** Gemini events specify 1–2 minutes [5], ~3 minutes [2][4], or 4 minutes [3]; your 2-minute trailer fits [5] only.
- **Vonage verification method:** Enterprise docs highlight Verify with Silent Authentication and Identity Insights pre-checks to reduce SMS OTP fraud [9], whereas developer snippets and hackathon entries show SMS and WhatsApp flows [7][10].
- **Uncovered in all 25 results:**
  - **ClickHouse and chDB:** Not mentioned anywhere in the 25 results; judging criteria, embedded analytical SQL expectations, and winner write-ups are completely uncovered.
  - **15-second proof formats:** None of the 25 results define a 15-second proof standard for any sponsor.
  - **Gemini multimodal document reading:** Only a "best multimodal" subcategory is named [3]; no document-reading rubric appears.
  - **Sponsor rubrics and winner write-ups:** Aikido has no hackathon rubrics or winner write-ups [16]–[20]. Vonage's Hack This Fall winner spotlight cuts off before describing the app [8], and the DevNetwork winner lacks a technical write-up [10]. Tavily's rubric weights are omitted [11][12], and [15] does not confirm whether that showcased project won.
  - **Synthetic data:** A submitter asked Google Cloud judges whether realistic synthetic data is acceptable [3], but the answer is cut off.

## Queries

- Google Gemini hackathon judging criteria multimodal document winning projects
- Vonage Verify hackathon sponsor prize SMS verification winning projects
- Tavily hackathon sponsor prize AI agent search grounding winners
- Aikido Security hackathon prize criteria SAST dependency scanning winners
- developer tool sponsor hackathon judging criteria winning project writeups

## Sources

1. [Build with Gemini XPRIZE: Submission Walkthrough, Judging Criteria & Live Q&A](https://www.youtube.com/watch?v=51x6LQjJnQM)
2. [Gemini 3 Hackathon: Build what's next - Devpost](https://gemini3.devpost.com)
3. [How to Win the All Things Agentic Hackathon: Judging Criteria Live Q&A | Devpost Build Session](https://www.youtube.com/watch?v=DCXjvKmUIGY)
4. [Build with Gemini XPRIZE: $2,000,000 in prizes. Build with Gemini. Ship products that impact the world. - Devpost](https://xprize.devpost.com)
5. [Build with Gemini | Hack2skill](https://hack2skill.com/event/buildwithgemini)
6. [The Complete Developer’s Guide to Essential Hackathon Software: 10 Categories That Separate Winners from Participants](https://securityboulevard.com/2025/12/the-complete-developers-guide-to-essential-hackathon-software-10-categories-that-separate-winners-from-participants)
7. [Send verification request using SMS](https://developer.vonage.com/en/verify/code-snippets/send-request-sms-v2)
8. [Hack This Fall 4.0 Winner and Participants Spotlight](https://developer.vonage.com/en/blog/hack-this-fall-4-0-winner-and-participants-spotlight)
9. [Reducing SMS OTP fraud with Vonage network-powered solutions and Amazon Cognito | AWS Architecture Blog](https://aws.amazon.com/blogs/architecture/reducing-sms-otp-fraud-with-vonage-network-powered-solutions-and-amazon-cognito)
10. [DevNetwork [API + Cloud + Data] Hackathon 2025: Join the nation's largest challenge-driven API + Cloud + Data hackathon @ API World 2025! - Devpost](https://devnetwork--api-cloud-2025.devpost.com/project-gallery)
11. [100 Agents Hackathon - Pushing The Limits of Agentic AI: Bringing together the community, top open-source sponsors, and the most notable experts in AI to push the limits of AI Agents. - Devpost](https://100agents.devpost.com)
12. [Agentic AI Hackathon | NYC Tech Events - GarysGuide (#1 Resource for NYC Tech)](https://www.garysguide.com/events/hgvkgbm/Agentic-AI-Hackathon)
13. [Search-Powered Agents: Elastic X Tavily Hackathon · Luma](https://luma.com/search-hackathon)
14. [Web Agents Hackathon with Redis, Tavily, and CopilotKit [AI Tinkerers - New York City]](https://nyc.aitinkerers.org/p/web-agents-hackathon-with-redis)
15. [AI Tinkerers - New York City Hackathon — Winners, Projects, and Demos](https://nyc.aitinkerers.org/hackathons/h_NFPMYHfc0gw/showcase)
16. [Software Composition Analysis (SCA) | Aikido Security](https://www.aikido.dev/code/open-source-dependency-scanning-sca)
17. [8 Best Code Quality and Security Alternatives to SonarQube in 2026](https://hackernoon.com/8-best-code-quality-and-security-alternatives-to-sonarqube-in-2026)
18. [SAST Platform - Static Code Analysis | Aikido Security](https://www.aikido.dev/code/static-code-analysis-sast)
19. [Scanning Best Practices | Aikido](https://help.aikido.dev/code-scanning/scanning-practices)
20. [Aikido Security Review 2026: All-in-One AppSec](https://appsecsanta.com/aikido)
21. [Judging Software for Hackathons | Live Scoring & Custom Criteria](https://scorejudge.com/judging-software-for-hackathons)
22. [What Does a Good Hackathon Submission Look Like? - DEV Community](https://dev.to/dorahacks/what-does-a-good-hackathon-submission-look-like-5398)
23. [Hackathon Judging Criteria & Scoring Rubric | Map D](https://mapdevents.com/hackathon-judging-criteria)
24. [DeveloperWeek 2026 Hackathon: Join the nation's largest challenge-driven in-person and online hackathon @ DeveloperWeek 2026! - Devpost](https://developerweek-2026-hackathon.devpost.com/details/sponsors)
25. [Understanding hackathon submission and judging criteria: What really counts](https://info.devpost.com/blog/understanding-hackathon-submission-and-judging-criteria)
