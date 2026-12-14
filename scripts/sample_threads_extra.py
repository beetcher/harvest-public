"""More invented sample conversations (round two), for a richer fake archive.

Like sample_threads.py, all of this is made up for testing the plumbing. None of
it is Todd's real history. These add:

  * more threads on both platforms, spread from 2023 to 2026
  * a second account ("consulting"), since the importer keys ids by account
  * edge cases: an untitled thread, unicode and emoji, text full of search
    operators and quotes, a message longer than one 900-character chunk,
    single-message threads, the same title on both platforms and twice on one,
    an empty message, an assistant-only thread and a system message

They stay clear of the words the original test questions search for, so the
round-one tests still mean what they meant.

Each entry is (title, platform, [(timestamp, role, text), ...]) with an optional
fourth item, the account (default "main").
"""

_LONG_SPEC = (
    "Spec draft for the household inventory app. Rooms hold containers, containers hold items, "
    "and every item has a photo, a purchase date, a warranty end date and a note. The first screen "
    "is search, because the main question is always where something is. Barcode scanning is a "
    "nice-to-have; typing a few letters must be enough. Sharing: one household, several people, "
    "everyone can edit, and every change is logged with who made it. Export to CSV at any time so "
    "the data never gets trapped. Reminders: thirty days before a warranty ends, and once a year "
    "for things like smoke detector batteries and furnace filters. Offline first: it has to work in "
    "the basement where the signal drops, then sync. Out of scope for version one: insurance "
    "valuations, receipts OCR, and anything to do with selling items. Open question: whether "
    "containers can nest (a box inside a bin inside a closet) or whether that's one level too many. "
) * 3

EXTRA_THREADS = [
    ("Q3 board deck outline", "anthropic", [
        ("2023-09-12T15:00:00+00:00", "user",
         "Outline the Q3 board deck: revenue against plan, the two hires, churn, and the ask for a "
         "bridge round. Keep it to ten slides."),
        ("2023-09-12T15:00:40+00:00", "assistant",
         "Ten slides: summary, revenue vs plan, pipeline, churn and why, product milestones, team, "
         "burn and runway, the bridge ask, use of funds, and questions."),
        ("2023-09-12T15:04:00+00:00", "user",
         "Decided: lead with runway, not revenue. The board will ask about runway first anyway."),
    ]),
    ("Sourdough starter rescue", "chatgpt", [
        ("2023-11-03T02:10:00+00:00", "user",
         "My sourdough starter smells like nail polish remover and has a grey liquid on top. Dead?"),
        ("2023-11-03T02:10:30+00:00", "assistant",
         "Not dead, just hungry. Pour off the hooch, discard all but a spoonful, and feed it twice a day "
         "at room temperature for a few days."),
    ]),
    ("Weekly planning", "chatgpt", [
        ("2024-01-08T14:00:00+00:00", "user",
         "Help me plan this week: two investor calls, the hiring loop for the designer role, and "
         "finishing the grant application by Friday."),
        ("2024-01-08T14:00:45+00:00", "assistant",
         "Put the grant in the mornings when you're freshest, the calls Tuesday and Thursday "
         "afternoons, and the hiring loop in one block on Wednesday."),
    ]),
    ("Weekly planning", "anthropic", [
        ("2024-03-04T14:30:00+00:00", "user",
         "Weekly planning again. This week it's the offsite agenda, a podcast recording and taxes."),
        ("2024-03-04T14:31:00+00:00", "assistant",
         "Taxes first so they stop hanging over you, the agenda next, and the podcast prep Thursday."),
    ]),
    ("Weekly planning", "anthropic", [
        ("2024-06-10T13:45:00+00:00", "user",
         "Same drill: planning the week. Product launch Wednesday, then nothing but follow-ups."),
        ("2024-06-10T13:45:30+00:00", "assistant",
         "Protect Monday and Tuesday for launch readiness and leave Thursday and Friday open for replies."),
    ]),
    ("", "chatgpt", [
        ("2024-02-14T20:00:00+00:00", "user", "quick one: how many tablespoons in a quarter cup?"),
        ("2024-02-14T20:00:05+00:00", "assistant", "Four tablespoons."),
    ]),
    ("Café menu ✨ for the open house", "anthropic", [
        ("2024-04-20T17:00:00+00:00", "user",
         "Menu for the open house café: crêpes, café au lait, a jalapeño cornbread, and something "
         "vegan. Make the signs friendly 😊 and keep the accents right (naïve, jalapeño, crème)."),
        ("2024-04-20T17:00:50+00:00", "assistant",
         "Crêpes with crème fraîche, café au lait, jalapeño cornbread, and a lentil soup that happens "
         "to be vegan. Signs: “Fresh crêpes ✨”, “Café au lait ☕”."),
    ]),
    ("Regex and search syntax questions", "chatgpt", [
        ("2024-05-15T16:00:00+00:00", "user",
         'Why does my search for "C++" AND (templates OR generics) NEAR(lambda, 5) return nothing? '
         "Also what does a* or -exclude do, and should I escape 'single quotes' and \"double quotes\"?"),
        ("2024-05-15T16:00:40+00:00", "assistant",
         "Most full-text engines drop punctuation, so C++ becomes just C. Quote the phrase, and check "
         "whether your engine supports NEAR, prefix* and -exclusion; many treat them as plain words."),
    ]),
    ("Household inventory app spec", "anthropic", [
        ("2024-07-01T18:00:00+00:00", "user", _LONG_SPEC),
        ("2024-07-01T18:01:30+00:00", "assistant",
         "This is a solid version-one scope. On nesting: allow one level of containers inside "
         "containers, and show the full path in search results."),
        ("2024-07-01T18:05:00+00:00", "user",
         "Decided: one level of nesting, offline first, and CSV export from day one."),
    ]),
    ("One-line reminder", "anthropic", [
        ("2024-08-09T12:00:00+00:00", "user", "Remind me that the furnace filter is a 16x25x1."),
    ]),
    ("Tool call with no text", "chatgpt", [
        ("2024-09-02T10:00:00+00:00", "user", "Look up today's sunrise time for Boulder."),
        ("2024-09-02T10:00:03+00:00", "assistant", ""),
        ("2024-09-02T10:00:09+00:00", "assistant", "Sunrise in Boulder today is at 6:32 AM."),
    ]),
    ("Generated release notes", "chatgpt", [
        ("2024-10-11T09:00:00+00:00", "assistant",
         "Release notes, version 2.3: faster sync, a dark mode, and a fix for the duplicate reminders bug."),
    ]),
    ("Custom instructions test", "chatgpt", [
        ("2024-11-20T21:00:00+00:00", "system", "The user prefers short answers with no bullet points."),
        ("2024-11-20T21:00:01+00:00", "user", "Summarize the three branches of the US government."),
        ("2024-11-20T21:00:20+00:00", "assistant",
         "Congress writes laws, the president carries them out, and the courts interpret them."),
    ]),
    ("Pricing tiers for the coaching program", "anthropic", [
        ("2025-01-14T16:00:00+00:00", "user",
         "Three pricing tiers for the AI coaching program: self-paced, cohort, and one-on-one. "
         "What should each cost?"),
        ("2025-01-14T16:01:00+00:00", "assistant",
         "Self-paced around $300, cohort around $1,500 for six weeks, and one-on-one at an hourly "
         "rate that makes it the obvious premium."),
        ("2025-01-14T16:06:00+00:00", "user",
         "Decided: self-paced $290, cohort $1,400, and one-on-one by application only. Open question: "
         "whether alumni get a discount on the next cohort."),
    ], "consulting"),
    ("Founder advisory call notes", "chatgpt", [
        ("2025-02-26T22:00:00+00:00", "user",
         "Notes from the advisory call with Priya: she's choosing between usage pricing and seats, "
         "her churn is in month two, and she wants an intro to a fractional CFO."),
        ("2025-02-26T22:00:40+00:00", "assistant",
         "Next steps: send two CFO names, share the month-two onboarding checklist, and suggest she "
         "test usage pricing with new customers only."),
    ], "consulting"),
    ("Workshop agenda: working alongside AI", "anthropic", [
        ("2025-05-06T15:30:00+00:00", "user",
         "Half-day workshop for a nonprofit team on working alongside AI. Hands-on, no jargon, and "
         "everyone leaves with one workflow they'll actually use."),
        ("2025-05-06T15:31:00+00:00", "assistant",
         "Open with a live demo on their own documents, then pairs pick one weekly task, build a "
         "prompt for it, and present back. Close with guardrails: what not to paste in."),
    ], "consulting"),
    ("Garden irrigation timer", "chatgpt", [
        ("2025-06-15T13:00:00+00:00", "user",
         "Drip irrigation timer for raised beds in Colorado heat: how long and how often?"),
        ("2025-06-15T13:00:30+00:00", "assistant",
         "Early morning, twenty to thirty minutes, every other day; daily during heat waves over 90°F."),
    ]),
    ("Podcast guest prep", "anthropic", [
        ("2025-08-19T18:00:00+00:00", "user",
         "Prep me for the podcast tomorrow: the host will ask about AI in small towns and whether it "
         "replaces jobs. I want three stories, not statistics."),
        ("2025-08-19T18:00:50+00:00", "assistant",
         "Three stories: the hardware store that answers inventory questions by text, the clinic "
         "that cut paperwork time, and the teacher who uses it to differentiate reading lists."),
    ]),
    ("Snowblower won't start", "chatgpt", [
        ("2025-12-02T15:00:00+00:00", "user",
         "Two-stage snowblower won't start after sitting all summer. Gas was left in it."),
        ("2025-12-02T15:00:40+00:00", "assistant",
         "Old fuel gums the carburetor. Drain it, add fresh fuel with stabilizer, and try the primer "
         "and choke; if it still won't run, clean the carburetor bowl."),
        ("2025-12-02T15:10:00+00:00", "user",
         "Drained it and cleaned the bowl, it runs. Note to self: stabilizer every spring."),
    ]),
    ("Reading list for the AI course", "anthropic", [
        ("2026-01-20T17:00:00+00:00", "user",
         "Reading list for the spring course, eight items, mix of short essays and one book."),
        ("2026-01-20T17:01:00+00:00", "assistant",
         "Seven essays across history, practice and ethics, and one book to anchor the term."),
    ]),
    ("Weekly planning", "chatgpt", [
        ("2026-03-02T14:00:00+00:00", "user",
         "Plan the week: board prep, two advisory calls, and a workshop on Friday."),
        ("2026-03-02T14:00:40+00:00", "assistant",
         "Board prep Monday and Tuesday, the calls Wednesday, and Thursday to rehearse the workshop."),
    ]),
    ("Trail crew volunteer day", "anthropic", [
        ("2026-09-10T16:00:00+00:00", "user",
         "Organizing a trail crew volunteer day in October: tools, waivers, lunch, and a sign-up sheet."),
        ("2026-09-10T16:00:45+00:00", "assistant",
         "Borrow tools from the county, put the waiver in the sign-up form, and cap it at twenty people."),
    ]),
]
