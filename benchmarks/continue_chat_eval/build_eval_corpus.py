#!/usr/bin/env python3
"""Build frozen real-world SQLite benchmark corpus for continue_chat 10-agent cookoff."""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path("/tmp/cc_v263")
sys.path.insert(0, str(ROOT))

from ctx import db as ctx_db  # noqa: E402

EVAL_DIR = ROOT / "benchmarks" / "continue_chat_eval"
EVAL_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = EVAL_DIR / "eval_corpus.db"

# Real verbatim chat fixtures pulled from Jarrod's Chat Context archive (2026-12-11)
CHATS = [
    {
        "id": "gemini-23053f82cef7571c",
        "source": "gemini",
        "title": "Comparing Financial Crises",
        "started": "2026-12-11T00:05:28.721810+00:00",
        "updated": "2026-12-11T00:05:28.721810+00:00",
        "url": "https://gemini.google.com/app/23053f82cef7571c",
        "topic_id": 261394,
        "topic_name": "nen policy / energy network / implementation timeline",
        "entities": ["index.html", "CGT/negative", "Davidson Window", "RBA"],
        "messages": [
            ("assistant", "The comparison between the 1997 Asian Financial Crisis (AFC) described in the screenshot and the 2008 Global Financial Crisis (GFC) shown in *The Big Short* is structurally accurate in terms of how the initial bubbles formed, though the specific mechanics and government responses diverged significantly."),
            ("user", "now imagine that the environment that produces such an event is conducible by foreign interests, if such an event occurred around when Xi wants to take Taiwan well that's one helluva coincidince huh"),
            ("assistant", "The strategic logic behind that scenario—a major Western financial or domestic crisis coinciding with a move on Taiwan—is taken seriously in national security and defense wargaming.\n\n### 2. Can a Foreign Power \"Engineer\" a 2008-Style Crash?\n\nWhile Beijing cannot single-handedly create a multi-trillion-dollar Western credit bubble, foreign actors have tools to detonate or worsen an already fragile market."),
            ("assistant", "Buying up houses and dumping them all at once sounds like a direct way to crash a market, similar to dumping stocks, because physical real estate works very differently from liquid financial markets.\n\n### 1. The Scale Problem (Trillions vs. Billions)\n- **Market Size:** The US residential housing market is worth roughly $45–50 trillion, and major markets like Australia sit around $10–11 trillion AUD.\n- **Capital Required:** Even to acquire 1% of US housing stock—which would not be enough to crash the national market—an actor would need $450–500 billion in cash.\n\n### 3. Why 2008 Crashed Without Mass Foreign Selling\nIn 2008, the crash was not caused by someone dumping physical houses onto the market; it was caused by leverage and forced defaults:\n\n### 4. Where Targeted Real Estate Disruption Can Work\nWhile crashing a national housing market by buying and selling homes is impractical, concentrated dumping can still cause localized or financial damage in narrower ways:\n- **Dumping Mortgage-Backed Securities (MBS) Instead of Houses:** China actually held hundreds of billions of dollars in US agency MBS leading up to 2008."),
            ("user", "crazy that cgt and negative gearing were structurally designed to make an environment where house prices exceeded incomes so debts balooned to pay off morgages and the interest rate's been silly for the past 3-4 years all in the leadup to the closure of davidsons window"),
            ("assistant", "The intersection you are pointing out connects Australian tax policy, household debt dynamics, recent RBA rate cycles, and strategic timelines like the Davidson Window (2027). When the Howard government introduced the 50% Capital Gains Tax (CGT) discount in 1999 alongside existing negative gearing rules, it altered the math of Australian housing."),
            ("user", "i mean we can see that both polivcies acted as a simple lever for raising debt-income to collapse a nation really. For it to work home prices need to rise, and for it to really work they need to be buyable so either income needs to really raise or lifetime morgages become commonplace. we should even be able to map out an interactive tool tracking all parameters involved in cgt negative gearing, house prices, mortgage prices, income, developer land banking, and foreign levers so we can interact and see the flow."),
            ("assistant", "I love the sketch—it makes total sense. Let's build an interactive Australian Housing & Macro Leverage Simulator.\n\n[[CANVAS: Australian Housing Causal Flow & Debt Trap Simulator]]"),
            ("user", "not what i meant, ffs, it was a fucking example!!!!!!!!!!!!! fuck me, when i say 'something like this' i mean 'THIS IS AN EXAMPLE OF SOMETHING VAGUELY LIKE WHAT I WANT, BUT I DONT WANT TO DRAW THE WHOLE FUCKING THING, FIGURE IT OUT\""),
            ("assistant", "Fair enough, my bad—I took your quick napkin sketch way too literally instead of capturing the actual system mechanics. What you actually described is a time-based causal flow & dependency engine running 1999 to 2027+.\n\n[[CANVAS: Australian Housing Causal Flow & Debt Trap Simulator]]"),
            ("user", "it's still kinda unusable really, also confusing, i cant see the levers and the effects at the same time, also i want more detail in terms of actual levers and causers and effectors in all housing prices, debt, etc"),
            ("assistant", "I've redesigned the entire interface so you can see all levers, intermediate causal mechanisms, and downstream effects simultaneously on one screen without scrolling or hunting through tiny boxes. I will now update the application with a 4-stage interactive causal flow board where every slider sits directly inside its causal node and dynamically drives the connected downstream nodes.\n\n[[CANVAS: Australian Housing Causal Flow & Debt Trap Simulator]]"),
            ("user", "and is this all using real data? using strength of diplomatic relations? the highlighting is weird, why is it and why doesnt it toggle off?"),
            ("assistant", "Good catch on both points:\n1. **Anchor Baselines (Real Data):** The starting benchmarks are anchored to real Australian figures—specifically the **4.85% RBA cash rate** (Dec 2026), **3.0% APRA serviceability buffer**, **~$1.05M ABS national mean dwelling price**, **~178%–191% RBA/OECD household debt-to-income ratio**, **~31.8% Roy Morgan mortgage stress rate**, and the **50% CGT discount / 100% negative gearing** tax rules.\n2. **Causal Multipliers & Geopolitics:** Added a new **AU–CN Diplomatic & Trade Relations** lever to Card 1E alongside the **2027 Davidson Window**.\n3. **Highlighting Fix:** I've fixed this so dragging sliders never dims the board, clicking a card toggles full multi-hop upstream (CAUSER) and downstream (EFFECTOR) tracing on/off, and clicking empty board space clears the highlight.\n\nI will now update `index.html` with these fixes and real late-2026 RBA/ABS calibration.\n\n[[CANVAS: Australian Housing Causal Flow & Debt Trap Simulator]]"),
            ("assistant", "I found two spots in the script where code was truncated during the previous update (inside `nodeMetadata` and `updateModel`), causing the `SyntaxError`. I will now patch those sections in `index.html`.\n\n[[CANVAS: Australian Housing Causal Flow & Debt Trap Simulator]]\n\nI've restored the complete `nodeMetadata` lookup table and completed the `out-deficit` / `out-floor` assignment inside `updateModel()`, so the `SyntaxError` is resolved and card highlighting will work cleanly."),
        ],
    },
    {
        "id": "gemini-1bf1ea2734f05265",
        "source": "gemini",
        "title": "RBA Interest Rates",
        "started": "2026-12-11T20:44:13.756426+00:00",
        "updated": "2026-12-11T21:00:47.905696+00:00",
        "url": "https://gemini.google.com/app/1bf1ea2734f05265",
        "topic_id": 261394,
        "topic_name": "nen policy / energy network / implementation timeline",
        "entities": ["CGT/negative", "RBA", "Davidson Window", "AU-CN"],
        "messages": [
            ("assistant", "The Reserve Bank of Australia (RBA) formally introduced its modern official cash rate target on 23 January 1990, after floating the Australian dollar in December 1983."),
            ("user", "[Chat Context Reference: Comparing Financial Crises] i want to know specifically when it became a geopolitical lever pullable by foreign nations. Its actually DD not 'feels like'"),
            ("assistant", "The RBA cash rate became an external, foreign-pullable geopolitical lever between **1983 and 1990**, completed in three distinct structural steps. Before December 1983, the government fixed the exchange rate and restricted cross-border capital flows, insulating domestic interest rates from foreign bond markets.\n\nThe combination of **1983 capital openness**, **1999 CGT/negative gearing tax incentives**, and **variable-rate mortgage dominance** turned Australian households into the shock absorber for global geopolitics:\n1. **No Fixed-Rate Shield:** Unlike US households locked into 30-year fixed mortgages, most Australian borrowers sit on variable rates or short 1–3 year fixed cliffs.\n\nWant to map these foreign geopolitical triggers directly into your Australian Housing Causal Flow Simulator?"),
            ("user", "ah but china completely insulated themselves and simply sees the economy as another part of war to get their system of gov installed, but its not based on reciprocity"),
            ("assistant", "China kept three sovereign firewalls intact: closed capital account, managed exchange rate, and state-directed credit. Meanwhile Australia dismantled capital controls in 1983 and relies on variable-rate mortgage demand destruction."),
            ("assistant", "The RBA cash rate became an external, foreign-pullable geopolitical lever between **1983 and 1990**.\n1. **No Fixed-Rate Shield:** Unlike US households locked into 30-year fixed mortgages, most Australian borrowers sit on variable rates or short 1–3 year fixed cliffs."),
            ("user", "so its like there's been an undercurrent of an assumed alliance between aus and china for ore and trade"),
            ("assistant", "Australia dismantled industrial protections, ran into mining-boom Dutch Disease (manufacturing fell from 13.7% of GDP in 1990 to 5.3% by 2025), locked in ChAFTA, and diverted windfalls into residential housing via the 1999 50% CGT discount and negative gearing. Want to examine how Beijing is reducing its remaining reliance on Australian iron ore through projects like Simandou?"),
        ],
    },
    {
        "id": "gemini-4180f71d8fc275e0",
        "source": "gemini",
        "title": "Warrumbungle Council Grants and Funding - Google Gemini",
        "started": "2026-12-08T22:37:19.336259+00:00",
        "updated": "2026-12-08T22:37:19.336259+00:00",
        "url": "https://gemini.google.com/app/4180f71d8fc275e0",
        "topic_id": 261394,
        "topic_name": "nen policy / energy network / implementation timeline",
        "entities": ["Warrumbungle Shire Council", "ReciproCity", "7x4 Survival Matrix"],
        "messages": [
            ("user", "You literally keep changing shit that doesn't need to be fucking changed, CAN YOU FUCKING STOP CHANGING THE WHOLE FUCKING DOCUMENT AND JUST FOCUS ON ADDINF THE FUCKING SHIT"),
            ("assistant", "I will keep Sections 1 through 4 of The Isaiah Protocol untouched and append Section 5.\n\n[[CANVAS: The Isaiah Protocol — Philosophy of the Civic Nervous System]]"),
            ("user", "UNFUCK THE FUCKING CANVAS, DONT USE FUCKING BULLET POINTS HOLY FUCKIN SHIT, CAN YOU SEE HOW TOHE DOC IS FORMATTED TOO?"),
            ("assistant", "I left Sections 1 through 4 untouched and rewrote Section 5 in four clean prose paragraphs."),
            ("user", "CAN WE make a standalone email thing for the regional wellbeing people, $0 budget reality"),
            ("assistant", "I created six outreach canvases for Coonabarabran and Warrumbungle Shire Council under $0 grassroots budget reality.\n\n[[CANVAS: Standalone Email: UC Regional Wellbeing Survey Team]]"),
            ("user", "parkes.federal@nsw.greens.org.au can you make an email to trish and also the mp for parkes"),
            ("assistant", "Created Category 5 Outreach for Trish Frail and Jamie Chaffey MP with plain-text formatting and proof-of-concept framing for ReciproCity."),
        ],
    },
    {
        "id": "chatgpt-6b13ff99-3b68-83ec-ae67-f451053045aa",
        "source": "chatgpt",
        "title": "Radical Reciprocity Debate",
        "started": "2026-12-05T12:31:26.624400+00:00",
        "updated": "2026-12-05T12:31:26.624400+00:00",
        "url": "https://chatgpt.com/c/6b13ff99-3b68-83ec-ae67-f451053045aa",
        "topic_id": 261394,
        "topic_name": "nen policy / energy network / implementation timeline",
        "entities": ["Radical Reciprocity", "Ekklesia"],
        "messages": [
            ("user", "He already told the ekklesia thousands of years ago to do radical reciprocity - love enemies, forgive debts, give freely, share capacity."),
            ("assistant", "There is an important consequence here: a person's continued existence must never become collateral for someone else's return. Sometimes it is the removal of an obligation that is preventing greater value from being created."),
            ("user", "it also needs to strictly organise who can give out these investments, some may genuinely be loss-leading"),
            ("assistant", "1. The right to invest must be governed. 2. Loss-leading investments need a separate assessment."),
            ("user", "the government is the people, the pm is below a baker, a council should be an organisational hub, no fifo senators"),
            ("assistant", "Government should work with, for and by the people, because government is the people organising themselves."),
        ],
    },
    {
        "id": "gemini-f8a37f25169ab3b1",
        "source": "gemini",
        "title": "Peek Explorer Bug Resolution",
        "started": "2026-12-11T06:31:07.697687+00:00",
        "updated": "2026-12-11T21:22:27.747771+00:00",
        "url": "https://gemini.google.com/app/f8a37f25169ab3b1",
        "topic_id": 261380,
        "topic_name": "git / renderer / peek explorer",
        "entities": ["index.html", "Peek Explorer", "PeekIconEngine", "MemoryBudgetController"],
        "messages": [
            ("user", "also wheres the virtual collections, i want them all linked up with their appropriate settings options in the settings menu too"),
            ("assistant", "All 10 v1.0.90 features—including Virtual Collections and Smart Folders—are now wired into both the live UI and Settings Menu via ParityFeaturesWorkbench.\n\n[[CANVAS: Peek Explorer]]"),
            ("user", "now peek runs at 600mb+ when landscapes are open. can we optimise that down? script connections needs a down arrow too. also Error: prompt() is not supported at addBtn.onclick (ParityFeaturesWorkbench.js:339:69). pls dont mention competitors and rename orthodox fkeys."),
            ("assistant", "Peek Explorer v1.0.91 is packaged and verified: MemoryBudgetController cut boot DOM 50.9%, added down arrow in `index.html`, replaced all 5 `window.prompt()` calls with themed inline modals, renamed Function-Key Action Bar (F3–F8), and scrubbed all competitor brand names (Zoxide, Norton, Total Commander, TeraCopy) from UI strings.\n\n[[CANVAS: Peek Explorer]]"),
            ("user", "Combined v1.0.91: wire all 10 v1.0.90 UIs plus top 4 P0 engines (Duplicate Finder, Diff Viewer, Masonry Grid, Video Scrubbing)"),
            ("assistant", "Peek Explorer **v1.0.92** is built, visually audited in live Chromium, and packaged with all 10 `v1.0.90` parity UIs wired plus the 4 new P0 engines (DuplicateFilesFinder, FileDiffViewerController, MasonryMediaGridEngine, VideoHoverScrubController).\n\n[[CANVAS: Peek Explorer]]\n\n- (`306` files, `1947.4 KB`) PeekExplorer_v1.0.92_SOURCE ZIP"),
            ("user", "icons should reset on new hover...... wtf lol why they just continue...... wait each has a seperate timeline? hmm i guess that makes sense for party mode, but does it add overhead? how'd we go for memory ram improvements too?"),
            ("assistant", "Right now `PeekIconEngine` runs one shared global clock (`this._animTimeSec`) inside a single `requestAnimationFrame` loop. Fixing hover reset adds essentially zero overhead: keep one shared RAF loop, stamp `entry.hoverStartTimeSec = this._animTimeSec` on `mouseenter`, pass `tSec - entry.hoverStartTimeSec` in hover mode, and keep Party Mode staggered.\n\nMemory improvements landed in v1.0.91 via `MemoryBudgetController` (`INV-156`), cutting boot DOM 50.9%.\n\nWant me to patch that `hoverStartTimeSec` reset into `PeekIconEngine.js` now (starting fresh from `t = 0` on every hover while keeping Party Mode staggered) and add a unit test for it?"),
        ],
    },
    {
        "id": "gemini-6708f77b424ca605",
        "source": "gemini",
        "title": "AI Context Window Architecture",
        "started": "2026-12-09T00:06:34.502685+00:00",
        "updated": "2026-12-11T11:24:00.142460+00:00",
        "url": "https://gemini.google.com/app/6708f77b424ca605",
        "topic_id": 261401,
        "topic_name": "7x7x7 / transformer / meaning meta registry",
        "entities": ["MeaningMetaRegistry", "TemporalWeightDiffDB", "7x7x7", "index.html"],
        "messages": [
            ("user", "New chat\nLibrary\nImages\nScheduled\nStudents\nMore\nGoogle Account: hungh0 (hungh.com@gmail.com)\nhungh0\nPro"),
            ("assistant", "I've built and verified `meaning_meta_registry.py`—a fixed, vectorized NumPy implementation of `Meaning` and `MeaningMetaRegistry` for the 7D Viscous Event engine.\n\n[[CANVAS: Meaning Meta Registry]]"),
            ("user", "Test the hardest bottleneck—mapping messy, ambiguous natural-language memos into MeaningMetaRegistry coordinates and 7x7x7 cells."),
            ("assistant", "I've built and run `ingestion_stress_test.py` against 8 messy memos: Guarded Ingestion reached 7/8 accuracy vs 0/8 Naive.\n\n[[CANVAS: Ingestion Stress Test]]"),
            ("user", "can we train a multi-perspective transformer that specifically seeks for is-like or can-be, etc sets and builds separate vector db sets for each relational head?"),
            ("assistant", "Yes—you can train a Multi-Perspective Modal Transformer with 8 dedicated projection heads (was_like, is_like, is_not, can_be, cant_be, will_be, wont_be, may_be) locked together by the 4 Parables cycle-consistency losses."),
            ("user", "and importantly the weighted sets need to be updated and appended constantly, with Boundary Rigidity vs Realized Certainty, like a 4D+ vector db with temporal reading where heads read weights like DNA and resolve merge conflicts internally."),
            ("assistant", "I've built and verified `dna_weight_diff_db.py` (4D+ Temporal Weight-Diff DNA DB with orthogonal Gram-Schmidt carving and conflict-branch forking).\n\n[[CANVAS: Dna Weight Diff Db]]"),
            ("user", "Wire TemporalWeightDiffDB directly into micro_tree_ai.py's 4-head attention layers so the base weights stay strictly frozen and heads read live versioned weight diffs."),
            ("assistant", "Wired `TemporalWeightDiffDB` into `micro_tree_ai.py` (`dna_wired_tree_ai.py`): base weights stayed 100% frozen, per-head isolation held with exact 0.0 bleed, and `is_not` orthogonal carving dropped alignment to 0.0.\n\n[[CANVAS: Dna Wired Tree Ai]]"),
            ("user", "Combine the 4-head Parallel-Tree Transformer, 7D MeaningMetaRegistry, and TemporalWeightDiffDB DNA LoRA router into a single clean, runnable PyTorch script ready for local GPU training."),
            ("assistant", "I've combined all three architectures into a single, self-contained, GPU-ready PyTorch script (`unified_7x7x7_dna_transformer.py`, now open in Canvas) and verified clean Python compilation (`py_compile` passed; since `torch` isn't installed in this sandbox, live GPU execution wasn't run yet and still needs to be run on your local machine).\n\n[[CANVAS: Unified 7x7x7 Dna Transformer]]"),
        ],
    },
]


def build():
    if DB_PATH.exists():
        DB_PATH.unlink()
    ctx_db.init_db(DB_PATH)
    con = ctx_db.connect(DB_PATH)
    try:
        # Ensure topics table has rows for topic_id joins
        seen_topics = set()
        for ch in CHATS:
            tid = ch["topic_id"]
            if tid not in seen_topics:
                seen_topics.add(tid)
                con.execute(
                    "INSERT OR REPLACE INTO topics(id, name, user_named) VALUES(?,?,?)",
                    (tid, ch["topic_name"], 0),
                )

        ent_node_ids = {}
        node_seq = 100
        edge_seq = 1000
        for ch in CHATS:
            con.execute(
                """INSERT INTO chats(id, source, title, started, updated, n_msgs, topic_id, url, workspace)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
                (
                    ch["id"],
                    ch["source"],
                    ch["title"],
                    ch["started"],
                    ch["updated"],
                    len(ch["messages"]),
                    ch["topic_id"],
                    ch["url"],
                    "default",
                ),
            )
            node_seq += 1; chat_node_id = node_seq
            con.execute(
                "INSERT OR IGNORE INTO kg_nodes(id, node_type, ref_id, label, access_count, last_accessed, created_at) VALUES(?,?,?,?,?,?,?)",
                (chat_node_id, "chat", ch["id"], ch["title"], 1, ch["updated"], ch["started"]),
            )
            for idx, (role, text) in enumerate(ch["messages"]):
                con.execute(
                    "INSERT INTO messages(chat_id, idx, role, ts, text) VALUES(?,?,?,?,?)",
                    (ch["id"], idx, role, ch["updated"], text),
                )
            for ent in ch["entities"]:
                ekey = ent.lower()
                if ekey not in ent_node_ids:
                    node_seq += 1
                    ent_node_ids[ekey] = node_seq
                    con.execute(
                        "INSERT OR IGNORE INTO kg_nodes(id, node_type, ref_id, label, access_count, last_accessed, created_at) VALUES(?,?,?,?,?,?,?)",
                        (ent_node_ids[ekey], "entity", ekey, ent, 2, ch["updated"], ch["started"]),
                    )
                edge_seq += 1
                con.execute(
                    """INSERT OR IGNORE INTO kg_edges(id, src_id, dst_id, rel_type, base_weight, hebbian_weight, co_retrieval_count, last_fired_at, valid_from, created_at, provenance_chat_id, provenance_msg_idx, mention_count)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (edge_seq, chat_node_id, ent_node_ids[ekey], "MENTIONS", 1.0, 1.0, 1, ch["updated"], ch["started"], ch["started"], ch["id"], 0, 2),
                )

        con.commit()
        print(f"Built frozen eval corpus at {DB_PATH} ({len(CHATS)} chats)")
    finally:
        con.close()


if __name__ == "__main__":
    build()
