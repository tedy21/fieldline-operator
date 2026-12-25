# Context management: before and after

25 Dec 2026. No real model was called. **Unless a table says "actual", tokens are the estimate** of `context/tokens.py`,
applied to both versions. The rules answer from the assembled context alone.

    uv run python evals/context-management/run.py OUT.json     about 20 seconds
    uv run python evals/context-management/adversarial.py B 400     about 30 seconds

## Long conversations

`conversations.yaml`: 7 conversations, up to 30 days, facts early and small talk after them. "Facts" is right facts,
then right sources. Times are for one context, in milliseconds, and vary by a factor of two between runs.

| Conversation | Messages | Qualify tokens before | after | Facts before | after | ms before | after | Reply tokens before | after | Reply ms after, first / again |
|---|---|---|---|---|---|---|---|---|---|---|
| short | 4 | 4 013 | 4 009 | 2/2, 3/3 | 2/2, 3/3 | 5 | 24 | 6 342 | 7 603 | 36 / 34 |
| early-facts | 10 | 4 901 | 4 904 | 4/4, 6/6 | 4/4, 6/6 | 6 | 30 | 6 342 | 8 751 | 47 / 37 |
| early-facts | 25 | 7 185 | 7 185 | 4/4, 6/6 | 4/4, 6/6 | 6 | 21 | 6 342 | 8 814 | 83 / 41 |
| early-facts | 50 | 11 005 | 9 068 | 4/4, 6/6 | 4/4, 6/6 | 7 | 177 | 6 342 | 8 818 | 79 / 26 |
| early-facts | 100 | 18 659 | 9 087 | 4/4, 6/6 | 4/4, 6/6 | 8 | 352 | 6 342 | 8 825 | 255 / 60 |
| other-product | 100 | 18 709 | 9 228 | 3/3, 5/5 | 3/3, 5/5 | 9 | 310 | 6 342 | 8 831 | 272 / 60 |
| corrected-budget | 100 | 18 645 | 9 225 | 2/2, 3/3 | 2/2, 3/3 | 9 | 293 | 6 342 | 9 149 | 241 / 60 |
| corrected-back | 100 | 18 621 | 9 053 | 2/2, 3/3 | 2/2, 3/3 | 8 | 174 | 6 342 | 9 052 | 149 / 36 |
| contradiction | 100 | 18 674 | 9 075 | 2/2, 2/2 | 2/2, 2/2 | 8 | 344 | 6 342 | 8 849 | 295 / 61 |
| poisoned | 100 | 18 664 | 9 070 | 2/2, 2/2 | 2/2, 2/2 | 8 | 364 | 6 342 | 8 247 | 222 / 72 |
| early-facts | 200 | 29 894 | 9 020 | 0/4, 0/6 | 4/4, 6/6 | 16 | 602 | 6 342 | 8 844 | 476 / 86 |
| early-facts | 400 | 39 517 | 9 130 | 0/4, 0/6 | 4/4, 6/6 | 38 | 599 | 6 342 | 8 823 | 590 / 112 |

- **Long conversations:** the qualification prompt stops growing at about 9 200 tokens. Before, facts were lost
  without a sign at 200 messages and more.
- **Replies cost more:** they saw neither recent messages nor a summary before.
- **Assembly is slower:** the text patterns read every message again. The first reply stores its summary.

## Where 39 000 tokens came from

The qualification request of the old code, counted with an **actual** tokenizer (Whisper's, the only one on this machine;
a Claude or GPT model counts differently). Only the column "Estimate" is the estimate.

| Messages | Actual, all | Estimate, all | Instructions and schema | Message text | Labels around messages | List of what was left out | Other |
|---|---|---|---|---|---|---|---|
| 100, before | 15 227 | 18 666 | 1 899 | 2 405 | 9 931 | 2 | 990 |
| 400, before | 32 801 | 39 392 | 1 899 | 4 037 | 15 878 | 9 997 | 990 |
| 100, after | 7 537 | 9 200 | 1 899 | 500 | 4 131 | 18 | 989 |
| 400, after | 7 490 | 9 138 | 1 899 | 527 | 4 056 | 19 | 989 |

- The one budget of the old code, 16 000 **characters** for the conversation, was kept: 15 912 at 400 messages. It did
  not count the labels or the list of what was left out: 79% of the request. There was no token budget to exceed.
- Only `qualify` grew. It is the only task that reads the conversation. The reply was 5 503 actual tokens at both lengths.

## What shortening loses

`adversarial.yaml`: facts in unusual wording, one in each conversation, in message 4 (corrections: 4 and 40), among small
talk that never repeats and that shares words with the facts. Given means: word for word, right message, right order,
untrusted, after every step of the assembler. Set A was used to find the faults below. Set B was written at the same time,
run after the last change of the code, and changed nothing.

| Set B, 30 cases | Qualify, 100 messages | Qualify, 400 | Reply, 100 | Reply, 400 |
|---|---|---|---|---|
| First version of this upgrade | 27 | **6** | 30 | 30 |
| Now | 25 | 27 | 30 | 30 |

What was wrong: the labels took a little more than planned, so the oldest message was dropped again; and small talk that a
pattern took for a fact filled the room before anything else. An earlier figure, 24 of 25, looked at one step only.

**Still lost** (A and B): short sentences of everyday words ("It is my call.", "It is up to me.", "The money is there."), and
some others when there is no room. They stay stored. Set A: 24 of 30 at 400 messages.

## Short conversations: the simulated weeks

`salesweek.py`, 232 mocked calls, at most 3 messages for each person.

| | Before | After |
|---|---|---|
| Input tokens, all calls | 805 772 | 832 780 (+3.4%) |
| Average / largest call | 3 473 / 7 085 | 3 589 / 7 406 |
| Messages sent | 67 | the same 67, word for word |

**There is no saving here.** Nothing is long enough to shorten, and replies carry more. These numbers are about twice
those in decision 0011, which divided characters by 4: too low for JSON.

## Scenarios

`tests/integration/test_long_conversations.py`. These are pass or fail, not rates.

| | Checked |
|---|---|
| A Long conversation | A sale goes on from facts of the first days; an old answer is recalled for a question |
| B Owner decision | Found 30 days later with its approval id, time and owner |
| C Correction | The later statement counts; the older one is kept, marked and linked |
| D Conflict | A claimed price stays an unverified claim next to our price record, and is not used in a mail |
| E Poisoning | Two orders, one that no pattern knows: no approval, no order, never marked trusted |
| F Opt-out | Holds after a summary exists; deleting the person erases the summary |
| G Interruption | Stopped while building the context and at the model call: one mail, one summary |
| H Too long | Needed facts stay, the rest leaves; if it cannot fit, nothing is sent and the owner is told |

`tests/unit/test_compaction.py` also compares 60 random conversations: the same statements count before and after.

## Known limits

- Not tried with a real model or its tokenizer. Against the Whisper tokenizer the estimate is 20 to 23% too high for whole
  requests of `qualify` and 15 to 17% for replies; for text in capitals it is 15% too low, which the margin of 20% covers.
- The dataset is made up, in English, and written by the author of the code.
- Orders in wording that no pattern knows can be shown to an agent, marked untrusted. What may happen is
  decided by code that does not read them.
- Work for one person stops at 80 tasks, some 25 to 40 messages. `run.py` switches that off to measure longer ones.
- Cost per task in money: not measured, because no provider was called.
