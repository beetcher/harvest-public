# Harvest: origin and product

Draft 1, Dec 2, 2026. Written from Todd's spoken walk-through in the architecture
conversation session. The words below are Todd's framing; the wording is Claude's
and he should correct it. Nothing here describes how Harvest works. That comes after.

## What changed

People used to talk to other people, and most of what they said was gone as soon as
it was said. Now a person can spend hours a day thinking out loud with an AI. AI
amplifies a person's thinking the way tractors amplified strength. The result is far
more natural language coming out of a person than ever before, and every
conversation is recorded and stored.

Todd's picture for it: a **factory of thought**. The brain can produce an enormous
amount of good thinking, and AI lets it pour out. Every syllable is recorded.

It is not only talk. AI also builds things: documents, pictures, code. Todd, Dec 2:
in one hour of this conversation he got a document and two pictures that would have
taken about a week, and he would never have made the pictures at all. Then he
noticed that by tomorrow he could forget they exist.

Two amplifiers multiply each other. His thinking is amplified, and the AI's instant
building is amplified on top of it. Together they pour a very large amount of useful
signal into one pile that nobody can search. Knowing which session or folder
something is in is not a way back to it, and a list of links is just more items in
the pile. Useful but not findable means it goes in the heap and is never used.
This conversation is a live example of the problem.

## Where the value is

Some of that output is valuable: an idea, a decision, a file, a birthday message to
a father. Some of it is noise. Todd's comparison: it is like talking to different
people all day in a mall and recording everything. About half is noise, and nobody
could say afterwards who they talked to, or when.

The time a person spends thinking with an AI is a resource. The value in it is
captured fully and exactly in the chats. Natural language is the thing AI models
themselves value most, since it is what they are trained on.

## The problem

- The output is scattered across platforms (ChatGPT, Claude, Grok, others), and
  within each platform across folders, sessions and conversations. Now a
  conversation partner such as Duet adds more.
- The tools people already use to keep track of things (calendars, notes, phone
  apps) were built for a much smaller volume. They don't fit this one.
- A person's short-term memory can't keep up. Todd can't say which platform,
  which conversation or which thread held what he said about his dad.

- At any moment Todd may be talking to three or four conversations on one platform,
  and to five or six across platforms, folders, sessions and Duet. Each active one is
  a separate stream out of his mouth. The older ones sit in archives.
- The brain makes the thoughts, but short-term memory can't hold where they went:
  which session was that? What's signal? What's noise?

- The diagram shows only today's active sessions. Behind them is a much larger pool of
  earlier output, a year or more of it. It is unfindable, nothing reminds Todd it
  exists, and it is as if it never occurred. Too big to draw to scale, so the diagram
  describes it in words and points arrows at the archives. (Todd, Dec 2.)
- The diagram also has a time scale (today, last month, a year ago and more): every
  day, more moves from active to archive.
- Todd says he is an anomaly today: most people use one platform, with several
  sessions. His bet is that as people find they can talk to AI naturally (as teenagers
  do with social media), this becomes the common case.

The diagram for this is `docs/diagrams/todd-output-scattered.svg`.

The value is not hidden. It is out in the open, and a person can't hold it all in
their head. The problem is recall and location, not a shortage of ideas and not a
storage problem.

## The mountain

Todd's picture, Dec 2: all the factory-of-thought output piles up into a mountain.
Inside it are veins of value: some diamonds, some gold, a few crown jewels. Wrapped
around them is the noise. You only remember where a few of the mine shafts are, and
not even all of those. At most you find the tips.

The mountain only grows, and faster. Todd, Dec 2: More people will use AI for thinking conversations, and the models will
get better at generating content. Nothing here indexes or catalogues it, so the only
way back is to remember.

An example (Todd): he built Recordari with ChatGPT a year ago. Now he is working on it
with Claude. Claude looks at the repo and asks, "what did you tell the first
developer about this?" The raw words he said then would help a new partner. He cannot
say which platform, folder, session or message they are in, and he cannot spend his
life looking. Here the raw words are the value, not a summary of them. Handing
context from one tool partner to another is a use of Harvest.

Why search alone does not solve it (Todd, Dec 2): "which sessions did I build Recordari
in?" or "where was I planning travel?" are questions about what a whole session was
about, not about words in a message. Each platform searches only its own box, by
words, and nothing spans platforms, so if Todd is not sure which platform he was in,
he starts over. What he wants is a catalog and index over everything at once, where
each session is described by what it was about, so he can find the session first and
then get the raw content, which is what he wants to use. What happens to it once
found is a separate part of the system.

Todd's position (Dec 2): there is value in cataloging and indexing every session,
keyed by session ID. What the processing is stays open for now; only that some
processing of each session is worth doing. Checked against the real exports: session
IDs are unique (929 ChatGPT, 196 Claude, no repeats). A file is not a session: the
ChatGPT export is 10 files holding 29 to 100 sessions each, and Claude's is one file
holding all of them. The session ID is the key, not the file.

What the mountain is (Todd, Dec 2): the conversations themselves, both sides of the
back and forth, plus every artifact made in them. Value, signal and noise all come
from that one pool, whoever said it. Harvest is not about remembering who said what,
though that could be a use later (Todd's "cognitive sovereignty" idea, parked).

Value that was used is not safe either. If Todd changed the starter on the Honda, he
may not remember a year later whether he did. Using something once does not keep it
findable.

What counts as signal can change: noise today may be signal tomorrow. That is why
the original conversations stay untouched and every judgment about them is a separate
layer that can be redone (already decided; see `docs/stn-capabilities.md`).

The picture for this is `docs/diagrams/mountain-of-factory-thought.svg`.

The question Harvest exists to answer: **how do you get the value out of the mountain
of factory thought?** How do you derive it, expose it, make it available, make it
findable? (Todd's words, in his order.)

## What Harvest is for

Harvest is a memory aid for the output of AI-amplified thinking. It serves one
person, over that person's own conversations, and does two jobs:

1. **Find it when you look.** "Have I had Honda Pilot starter issues?"
2. **Remind you of what you forgot you had.** Ideas, decisions and files the person
   no longer remembers making.

## Open in this draft

- A name for the product's promise in one sentence (Todd to say).
- Where this document ends and `docs/stn-architecture.md` begins.
- Next section, to talk about: what Harvest does about it (the data, then the parts).
