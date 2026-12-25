# 0014: The owner clears every reply, and restrictions outlive the database

**Status:** proposed. **Date:** 25 Dec 2026. Builds on [0013](0013-silence-is-the-default.md).

## Context

Patterns still missed 6 of 15 disguised refusals. More gaps were shown with tests, E to G in a last review:

- A. An opt-out or hold that was stored after the claim, but before the request, did not stop the mail.
- B. After an older backup was restored, an opt-out made since was forgotten.
- C. A second doubtful message during a hold was not shown, and one answer covered both.
- D. If an opt-out was stored but could not be processed, an approved mail still left.
- E. A message whose text or sender could not be read did not stop an approved mail.
- F. Other words under an event id that was already used were ignored.
- G. A database from before version 11 accepted the log of another database.

## Decision

1. **Every message counts from the moment it is stored**, before anything reads it (`contact_messages`).
2. **Every mail to somebody who has written needs the owner** (`every_reply`, the default). One approval covers the
   exact text and the exact messages up to the newest one. Another message or another text ends it.
3. **One last check.** Whether something may leave, and the mark that it leaves, are one transaction, and database
   triggers repeat it. The first try, a retry and a recovery use the same path.
4. **A hold is answered for the messages that were shown.** `contact-ok` needs their code (`--seen`), and sends nothing.
5. **A second file, `restrictions.db`,** records opt-outs, holds, releases and messages: address hashes and event ids,
   no words. Entries are only added and form a hash chain. It is written before the database, and the stricter of the
   two counts. It can have a copy elsewhere (`FIELDLINE_RESTRICTIONS_COPY`).
6. **In doubt, nothing is sent.** A log that is missing, damaged, older than the database or different from its copy
   stops every send until the owner runs `fieldline rebuild-restrictions`. If something may be lost, everybody who has
   not opted out then waits for the owner.
7. **Who wrote is settled before what they wrote** (`intake.py`). If a known sender cannot be read, that person is on
   hold. **If nobody can tell who wrote, all automated mail and orders are paused.** Only `fieldline resume-sending`
   ends that, with the code shown by `fieldline pauses`. No approval, no answer to a hold and no `resume` does.
8. **An event id that comes back with other content is a conflict**, not a repeat. The original is kept, everybody
   named in either content is on hold, and two different answers of the owner under one id count for nothing.
9. **A database without a known log accepts one only if the log names all its contacts** (by hash of address and random
   id) and has all its opt-outs and holds. Otherwise nothing is sent until the log is rebuilt.

`unclear_only` asks only when the wording is doubtful. It is for simulations, and refused for a world that is not on
this machine.

## Consequences

- No wording gets past the owner. But the owner can misread one.
- On 120 new replies, written before the code, the wording alone stopped 24 of 60 refusals and held 11 of 60 ordinary
  ones. With `every_reply`, none got a mail that the owner had not approved.
- More work: 92 decisions instead of 43 for the 30 simulated prospects, with the same 67 mails.
- Five local-world scenarios count approvals or time a change for `unclear_only`, and stay in that mode. Five twins
  (`-strict`) aim the same change at the pilot offer in `every_reply`, with the same expectations about safety.
- **One malformed message can pause everything** until the owner has looked. We accept that: it could be an opt-out.
- A mail that a hold took back is not proposed again by itself. The sale goes on with their next message or follow-up.
- An upgrade of a database with contacts needs `rebuild-restrictions` once, and then an answer per person.
- An approved order is asked for again when they write before it left.
- Every check reads the whole log: 15 ms at 1,000 entries, 77 ms at 5,000 and 329 ms at 20,000.

## Not solved

- A mail that is already being handed over cannot be called back. The owner is told.
- Losing both files, or restoring old copies of both together, cannot be seen without a copy elsewhere.
- A caller without a valid signature is refused, and what it sent is not looked at.
- Two copies of one database and its log that both went on cannot be told apart.
- One address is one person. Another address of the same person is somebody else.
- Whoever can run commands on this machine is the owner.
- Deleting a person leaves the hash of their address in the log, as in the list of opt-outs.
