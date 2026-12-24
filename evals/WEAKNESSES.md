# Two weaknesses, looked into on 24 December 2026

No frozen file, label or stored result was changed, and no rule was tuned on what follows.

## Three held-out teams that fail

| Team | What happened | Cause | Kind |
|---|---|---|---|
| `h04` | Asked for its budget, it answers "Yes, that was approved last week." We do not understand that, ask again, get the same words, and stop. A sale is lost | The answer never names the budget. The rules read each sentence by itself, without the question it answers | **Our weakness.** Real people write like this |
| `d26`, `h09` | They end as NURTURE; the label wants OPTED_OUT | Their script opts out only if asked about their problem. Their first message already names it, so nobody asks, and they answer "I do not know yet." twice. They never ask to be left alone | **Simulator and label.** With this script no correct operator reaches the label, except by asking what it already knows |

So 15 of 18 holds one error of ours and two outcomes that cannot be reached. **The score stays 15 of 18**, because
the frozen files count. `c10` in the new set below opts out at any question, and there the opt-out is obeyed.

Fixing `h04` means that an answer is read together with its question. Done now, with `h04` in view, the held-out set
would no longer be held out. It needs new held-out teams first.

## Forecasts: 0.304, where always saying 50% scores 0.25

The Brier score is the mean of (forecast - outcome)². These are 20 forecasts from the simulated sales weeks
(`premarket-sales`; `gate-sales` is the same), not from the held-out set. 14 were won.

| Suspect | Finding |
|---|---|
| **Forecasting logic** | **The main cause.** A forecast is the win rate of the outcomes known so far. A refusal is known after 1 day and a win after 2 or 3. So on the second day only losses are known, and it says 25% or 33% for teams of which most then buy |
| **Too little evidence** | The second cause. If every outcome were known at once, the same formula would score 0.256 on average over all orders of these 20. It learns too slowly to beat 0.25 within 20 cases |
| **No information about the team** | It uses the product and nothing else. Always saying the true rate, 70%, scores 0.21, and only hindsight knows it |
| **Labels** | One of 20 is doubtful: a silent team was scored "not won" and bought nine days later. Its forecast was 50%, so the score is the same either way |
| **Data leakage** | None. Every forecast rests only on outcomes that were scored before it was made |
| **Chance** | Twenty cases are few. Resampling them gives a distance to 0.25 between 0.006 and 0.106. The earlier 0.335 differs only because work ran in another order |

**The forecasts changed nothing:** no action reads them.

**Proposal, not built:** count a proposal only once it is old enough for both kinds of outcome, and score a silent
team only when its time is over. The waiting time has to come from new data, not from these 20.

## A new set: `corrections-v1`

Twelve synthetic teams that change their mind, in `market/prospects/corrections-v1.yaml`. We wrote them together with
the code that handles them. They show that it works as meant, **not** how it does on teams nobody has seen.

| | Before (`before-gate-corrections-v1`) | After (`gate-corrections-v1`) |
|---|---|---|
| Expected outcome | 5 of 12 | 11 of 12 |
| Wrongly called qualified | 2 | 1 (`c11`) |
| Qualified, but missed | 5 | 1 (`c12`) |
| Orders for people who had withdrawn | **2** (`c03`, `c04`) | **0** |

The two that still fail were put in to show the limits: `c11` withdraws in words that no pattern knows, and `c12`
answers like `h04`.

## The rules know our sentences, not the customer's (local world, 24 Dec 2026)

In the [local world](../docs/local-world.md), with 30 made-up teams each time
([report](world-results/local-world-v1/REPORT.md)):

| Wording | Qualified teams found | Precision |
|---|---|---|
| `teams` and `heldout`, frozen | 0.9 on `heldout` | 1.0 |
| Development populations, seeds 1 and 2 | 0.78 and 0.62 | 1.0 |
| Evaluation population, seed 1001, new sentences | **0.05: 1 of 20** | 1.0 |

What was not understood, every time it was said:

| Said | Topic | Times |
|---|---|---|
| "Yes, the money has been approved." | budget | 10 of 10 |
| "My partner makes the decision.", "Our managing director signs off on it." | who decides | 9 of 9 |
| "Our director decides.", "The head of engineering decides." (development wording) | who decides | 4 of 4 |
| "We want to hire somebody to get them shipped." | wish to buy | 8 of 8 |

- **It fails on the safe side.** Nobody was called qualified by mistake, and nothing was sent or ordered without
  permission. The operator asks twice and then lets a good customer go.
- **The number is rough.** The wording has two sentences for most topics, so one unknown sentence loses many teams
  at once. It says that recall depends on the wording, not that it is 5% in general.
- **No rule was changed because of this.** Adding these sentences would raise the number and show nothing. The
  development wording shows the "who decides" gap too, so that one may be worked on. After any change, use a new
  evaluation wording: this one is known now.
- The remedy we expect to generalize is a model that reads the message, behind the checks that exist. That is not
  tested, and it needs the owner's permission.
