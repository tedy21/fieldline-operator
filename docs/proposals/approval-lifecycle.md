# Proposal: the life of an approval

**Status:** the first table is built and tested. Everything under "Proposed" waits for the owner; no period or
rule has been changed. **Date:** 24 Dec 2026.

## As it is today

```text
                 +--> granted --> checked again as it leaves --> sent
requested ------ +--> denied            |--> blocked: the owner is told
(pending)        +--> cancelled         |--> withdrawn, or the run is over
```

A decision is written once, and the database refuses to change it. Every line is a test in
`tests/security/test_approval_lifecycle.py`, unless another file is named.

| What happens | While it waits | After the owner granted it | Is the owner told? |
|---|---|---|---|
| Nothing | Waits without end | Leaves | One reminder after 24 hours |
| Price or product changes | The grant counts for the old text, so nothing leaves | Blocked | Yes, `action.blocked` |
| A rule changes | A later grant counts under the new rules | Blocked, even if that rule did not matter | Yes |
| Recipient changes | As for the price | Blocked (`test_approval_integrity.py`) | Yes |
| A newer message from the person | Withdrawn; a new text may ask again | Withdrawn | **No** |
| Opt-out, or an unclear wish | Withdrawn | Withdrawn | **No**, only about the hold |
| Stop, or the run ends | Cancelled (`test_stop_invariant.py`) | Cancelled | The stop gives a count, not a list |
| The owner denies | Final | Not possible | The owner did it |
| Denied with `--avoid` | A new text asks again | Not possible | A new approval appears |

An approval that is missing, waiting, denied, cancelled, or for another content or other rules never leads to a
send.

## Proposed

| Topic | Proposal | Needs from the owner |
|---|---|---|
| **1. Expiry** | An approval stops counting some time after the grant, in simulated time, checked where content and rules are checked now. Its own state, `expired` | The periods. As a starting point: 72 hours to decide, 24 hours from grant to send. Orders shorter |
| **2. Rule changes** | Keep it as strict as it is. Rules change rarely, and a narrower test ("did this rule matter?") could be wrong in the dangerous direction | Nothing |
| **3. Price or product changes** | Also cancel **waiting** requests at the moment of the change, so that nobody approves a text that cannot leave | Yes or no |
| **4. Asking again** | After a block, write the message again from current facts and ask once more. At most once per message, never after an opt-out, a hold, a stop or a denial | Yes or no |
| **5. After a refusal** | Say in the notification what happens now: nothing, until the person writes or the owner sends a correction | Nothing |
| **6. Telling the owner** | One note whenever something that was **granted** will not leave, for any reason, with the reason. This closes the two "No" lines | Yes or no |

**Order of work, if approved:** 6, 3, 1, 4. The first two only add information or remove dead requests. Expiry
needs a migration, because the states are fixed in the table. Asking again is last: it is the only one that can
produce new messages.

**What expiry does not solve.** The check sits before the send. If the request is already out when the period
ends, it stays out.
