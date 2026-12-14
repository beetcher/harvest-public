# Harvest test questions (real archive)

Step 4 of the plan. These run against Todd's real archive on the Mac. The
expected answers are **unknown** until Todd finds them with `scripts/query.py`
on the Mac: the cloud draft never saw the real archive, and nothing here is
invented. `tests/run_tests.py` marks an entry UNSCORED while its expected
threads or key facts say `unknown`.

How to fill an entry on the Mac:
1. Search: `scripts/query.py "..."`, `scripts/query.py --keyword "..."`, then `--thread ID`.
2. Put the thread title(s) and id(s) in `expected_threads` / `expected_ids`
   (several separated by ` | `), the date(s) in `dates`.
3. Put two or three short phrases a good answer must contain in `key_facts`,
   separated by ` | `. Keep them short and literal; scoring is a
   case-insensitive "does the answer contain this" check.
4. For a question with no answer in the archive, set `no_answer: true`.
   Only use dates inside the archive's range (NOTES.md).

Format: each entry starts with `## Q<number>` and has `key: value` lines.

## Q1
question: Has Todd ever discussed a bus transportation idea for colleges?
type: straightforward
expected_threads: unknown
expected_ids: unknown
dates: unknown
key_facts: unknown
no_answer: false

## Q2
question: What was the campground idea?
type: straightforward
expected_threads: unknown
expected_ids: unknown
dates: unknown
key_facts: unknown
no_answer: false

## Q3
question: What did I talk about around my Chicago trip?
type: needs two searches
expected_threads: unknown
expected_ids: unknown
dates: unknown
key_facts: unknown
no_answer: false

## Q4
question: What is think tanking for kids?
type: straightforward
expected_threads: unknown
expected_ids: unknown
dates: unknown
key_facts: unknown
no_answer: false

## Q5
question: What BMW repair have I discussed?
type: needs an exact name
expected_threads: unknown
expected_ids: unknown
dates: unknown
key_facts: unknown
no_answer: false

## Q6
question: Did I set up a Gemini account for Loop Outside images?
type: needs an exact name
expected_threads: unknown
expected_ids: unknown
dates: unknown
key_facts: unknown
no_answer: false

## Q7
question: Did I ever come up with a way to move university students between campuses on shared vehicles?
type: oddly worded
note: oddly worded version of Q1, avoids the words bus and college; expected answer should match Q1's
expected_threads: unknown
expected_ids: unknown
dates: unknown
key_facts: unknown
no_answer: false

## Q8
question: Did I ever plan a trip to Antarctica?
type: no answer
note: candidate only. Confirm on the Mac that nothing in the archive covers it; if something does, pick another question.
expected_threads: none
expected_ids: none
dates: none
key_facts: none
no_answer: unconfirmed

## Q9
question: What did I decide about the campground idea?
type: needs distill
note: added in step 9; needs a distilled answer
expected_threads: unknown
expected_ids: unknown
dates: unknown
key_facts: unknown
no_answer: false

## Q10
question: What did I conclude about think tanking for kids, and what were my next steps?
type: needs distill
note: added in step 9; needs a distilled answer
expected_threads: unknown
expected_ids: unknown
dates: unknown
key_facts: unknown
no_answer: false
