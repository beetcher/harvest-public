"""Invented sample conversations for the fake archive.

Everything here is made up for testing the plumbing in the cloud. It is NOT
Todd's real chat history, and nothing here should be read as what he actually
said or decided. The topics echo the plan's test questions so each tool has
something to find.
"""

# (title, platform, [(timestamp, role, text), ...])
THREADS = [
    ("Campus shuttle network for colleges", "chatgpt", [
        ("2025-03-14T18:02:11+00:00", "user",
         "Idea: a shared bus transportation service for colleges. Small schools in the Front Range "
         "can't each run their own shuttle, but a pooled network of buses could link campuses, "
         "airports and downtown on a schedule built around class times."),
        ("2025-03-14T18:02:40+00:00", "assistant",
         "A pooled shuttle cooperative could work. Revenue could come from per-student fees bundled "
         "into tuition, with routes optimized around semester calendars and move-in weekends."),
        ("2025-03-14T18:05:02+00:00", "user",
         "I like the semester-calendar angle. I have a CDL with a school bus endorsement, so I could "
         "drive the pilot route myself. Decision: start with two campuses and the airport run."),
        ("2025-03-14T18:05:30+00:00", "assistant",
         "Starting with two campuses and an airport loop keeps the pilot small. Next steps: talk to "
         "each school's transportation office and price a used 24-seat bus."),
    ]),
    ("Campground idea brainstorm", "anthropic", [
        ("2025-07-02T15:10:00+00:00", "user",
         "Campground idea: instead of booking a single campsite, you book a loop of small private "
         "campgrounds on ranch land, a few nights each, with the route planned for you."),
        ("2025-07-02T15:10:45+00:00", "assistant",
         "So the product is the route, not the site. Landowners earn from unused acreage, and campers "
         "get a guided multi-stop trip without hunting for availability."),
        ("2025-07-02T15:14:20+00:00", "user",
         "Exactly. I decided the first version is Colorado only, five ranches, and we test it with "
         "friends before taking money. Open question: insurance for landowners."),
    ]),
    ("Chicago trip planning", "chatgpt", [
        ("2025-09-18T13:00:00+00:00", "user",
         "Heading to Chicago next week for a conference. Want a deep-dish place near the Loop and a "
         "morning run route along the lakefront."),
        ("2025-09-18T13:00:30+00:00", "assistant",
         "For a run, the Lakefront Trail from Navy Pier south to the Museum Campus is about 3 miles. "
         "For deep dish, book ahead on weeknights."),
        ("2025-09-18T13:03:00+00:00", "user",
         "Also meeting a semiconductor contact for coffee while I'm there, need a quiet spot in River North."),
    ]),
    ("Think tanking for kids", "anthropic", [
        ("2025-11-05T16:20:00+00:00", "user",
         "Think tanking for kids: students work in small teams like a think tank, taking an open "
         "question about the future and building a position, evidence and a recommendation."),
        ("2025-11-05T16:21:00+00:00", "assistant",
         "That frames learning around judgment rather than recall. It overlaps project-based learning "
         "in structure but the output is a reasoned position, closer to policy work."),
        ("2025-11-05T16:24:30+00:00", "user",
         "Right, and it's not project-based learning, the point is preparing children for a world "
         "defined by change. I'll write a position paper and test it with one elementary class."),
    ]),
    ("BMW X3 battery replacement", "chatgpt", [
        ("2026-02-10T02:15:00+00:00", "user",
         "My 2016 BMW X3 won't start in the cold. I think the battery is dying. Is it an AGM battery "
         "and does it need to be registered after replacement?"),
        ("2026-02-10T02:15:40+00:00", "assistant",
         "The 2016 X3 uses an AGM battery, and yes, BMW recommends registering a new battery so the "
         "charging system adjusts. An OBD tool with battery registration can do it."),
        ("2026-02-10T02:18:00+00:00", "user",
         "I'll do it myself and register it with my OBD app. Ordered a 90Ah AGM."),
    ]),
    ("Gemini account for Loop Outside images", "chatgpt", [
        ("2026-04-22T19:40:00+00:00", "user",
         "Should I set up a Gemini account to generate images for the Loop Outside pitch deck? I need "
         "landscape shots of ranch campsites at golden hour."),
        ("2026-04-22T19:40:50+00:00", "assistant",
         "Gemini's image model handles landscapes well. A separate Google account keeps the project "
         "images apart from personal files."),
        ("2026-04-22T19:45:10+00:00", "user",
         "Done, I set up the Gemini account under the project email and generated six images for Loop Outside."),
    ]),
    ("Salmon spice rub", "anthropic", [
        ("2026-06-01T23:00:00+00:00", "user",
         "What spices did I use on the salmon last time? Smoked paprika, garlic, brown sugar?"),
        ("2026-06-01T23:00:20+00:00", "assistant",
         "Smoked paprika, garlic powder, brown sugar, a little cumin and salt. Bake at 400F for 12 minutes."),
    ]),
    ("MCP servers and harness loop", "anthropic", [
        ("2026-10-28T17:30:00+00:00", "user",
         "Explain how an MCP server relates to the harness. My understanding: tools live in MCP servers, "
         "the harness runs the loop, the model decides which tool to call."),
        ("2026-10-28T17:30:50+00:00", "assistant",
         "That's right. The harness sends the conversation and tool list to the model, runs whatever "
         "tool the model asks for through the MCP client, feeds the result back, and repeats until "
         "the model answers."),
    ]),
]

# A long thread so get_thread's cap and the distiller have something to chew on.
_long = [("2026-08-0%dT1%d:00:00+00:00" % (1 + i // 10, i % 10), "user" if i % 2 == 0 else "assistant",
          f"Senior living idea, part {i}: " + ("residents mentor local students in exchange for tech help. " * 6))
         for i in range(60)]
_long[-2] = ("2026-08-06T19:00:00+00:00", "user",
             "Final call on the senior living idea: pilot it at one community in Boulder in spring, "
             "with ten residents and ten students.")
THREADS.append(("Senior living mentorship idea", "chatgpt", _long))
