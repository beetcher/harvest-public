<!-- The one help text for Harvest. Edit it here. It feeds the web pop-up, the terminal's /help and the
     router's help match, so they can never disagree.
     "## Title {web}", "{terminal}" or "{both}" picks where a section shows (no tag means both).
     Plain lines are paragraphs, "- " lines are bullets, "> " lines are example questions the router
     matches on (never shown to readers). Describe only what the program really does today. -->

## About Harvest {both}
Harvest searches your own ChatGPT and Claude chat history. A session is one whole chat, start to finish. Harvest finds the sessions that might be what you remember. It does not decide which one is right.
> how does harvest work
> what can you do
> what is harvest
> who are you
> what can i ask you
> help

## Asking {web}
Type what you remember about a past chat, the way you would in a search box, and press Enter. Harvest looks by meaning and by exact words, then lists the sessions that might be it.
> how do I ask a question
> how do I search my chats
> what should I type in the box
> what is a session
> what does harvest search

## Asking {terminal}
Type what you remember about a past chat and press Enter. Harvest searches by meaning and by exact words and answers from what it finds, with the sessions it used listed as sources. Each highlighted "source" in the answer names where it came from (ChatGPT, Claude, Claude Code cloud) and opens that raw message in its own tab. After a search, three panels share the screen: Steering (the check boxes and Go), Summary (the answer) and Cards (Hard Search and the results). Each scrolls on its own, and its Expand button lets it fill the window; Back to all three, or Escape, puts it back as it was. On a phone the three are panels one under the other. For only a list of candidate sessions, use /find.
> how do I ask a question
> how do I search my chats
> what should I type
> what is a session
> what does harvest search

## The cards {web}
Each card is one session that might be what you want, best first. You see its title, where it came from, its date and a short excerpt from the matching part. Use Details to see how it was found. Pick the ones worth your time.
> what are the cards
> what does each result card show
> what do I see in the results
> what is a result

## Match strength {web}
The colour and the label on each card say how strongly it matched. Strong, good and possible are bands, not probabilities: they come from how the session was found (by meaning, by exact words, or both), how near the top of a search's list it came, and whether its summary matched. A possible match can still be the right one.
> what do the colors mean
> what does strong match mean
> what is match strength
> how are results ranked
> what does good match or possible match mean

## Details {web}
Details opens the card in place. It shows how the session was found, its best place in a search's list, whether its summary matched, and its id. Turns, length and artifacts show as unknown for now; Harvest can't tell yet.
> what does the details button do
> how do I see more about a result
> what is the session id
> what does best place mean

## Following up {web}
The box stays at the bottom. Ask again and the new results appear below, so you can scroll back through what you asked. Harvest remembers the conversation until you press New search or restart the server.
> how do follow-ups work
> how do I ask another question
> how do I start over
> what is new search
> does harvest remember what I asked

## Artifacts {web}
The Artifacts button at the top opens every file in your library, newest first; keep scrolling for more. Type a file's name, or what the chat around it was about, and press Search to list only the files that match; Show all goes back to the whole list. Each file shows its kind, platform, date and whether you uploaded it or the chat produced it. Download saves it when the library holds it; Open shows a file the export kept as text; Open the chat goes to the message it came from. When the library has no copy, the file says so and why. Nothing here calls a model.
> what is the artifacts button
> where is the list of artifacts
> how do I see all my artifacts
> what is the list of files

## The trace {web}
The small sprig in the lower right opens the trace: a live view of what Harvest is doing, step by step. Press Ctrl+` to open it from the keyboard. The switches choose how much to show, from just the flow up to every word sent. It can also replay a saved run.
> what is the trace
> how do I open the trace
> how do I see what harvest is doing
> what are the trace switches
> where is the trace icon

## Commands {terminal}
Type a question and press Enter, or use a command.
- /find <what you remember> lists candidate sessions for that one question and stops.
- /new starts a fresh conversation.
- /model and /prompt choose the model and the system prompt.
- /help shows this help; you can also just type a help question.
- /search <text> searches your chats even when the text looks like a help question.
- /trace shows or changes the trace switches; quit leaves.
> what commands are there
> how do I use find
> how do I start over
> how do I change the model
> how do I leave

## The trace {terminal}
/trace shows what Harvest is doing, step by step. Switches: flow, decisions, tokens, say, data, full, or a preset (judge, all, off), separated by commas, for example /trace flow,decisions. While tracing is on, each run is saved under runs/ and can be shown again with scripts/show_trace.py.
> what is the trace
> how do I switch the trace on
> what are the trace switches
> how do I see what harvest is doing

## Cost and privacy {both}
Harvest runs on your own computer, reading your Harvest Library. On your home network it asks for your password; still keep it on a network you trust. Each question makes a few small calls to a model, which uses a little of your API credit; reading Details costs nothing. In demo mode the archive is made up and no model is called.
> does this cost money
> who can see this page
> is my data private
> does harvest need a login
> how much does a question cost
