<!-- GENERATED from registry/ by `uv run fieldline render-docs`. Do not edit by hand. -->

# Rules

Enforced by code before every action, never by a model. When several rules apply, the strictest wins. When none applies, the action is refused.

Policy version: `1-5d433d523d0f`

## Decisions

| Decision | Meaning |
|---|---|
| `ALLOW` | Done at once. |
| `ALLOW_AND_NOTIFY` | Done, and the owner is told. |
| `REQUIRE_APPROVAL` | Waits until the owner approves this exact content. |
| `DENY` | Refused. No approval can override it. |

## Rules at a glance

| Rule | Title | Decision | Scope | Owner |
|---|---|---|---|---|
| R00 | Kill switch | `DENY` | business | owner-dev |
| R01 | Sandbox only | `DENY` | business | owner-dev |
| R03 | Opted-out contacts | `DENY` | business | owner-dev |
| R06 | Quoting a price | `REQUIRE_APPROVAL` | product: all | owner-dev |
| R07 | Offering a discount | `REQUIRE_APPROVAL` | product: all | owner-dev |
| R08 | Claims need evidence | `DENY` | product: all | owner-dev |
| R09 | New wording | `REQUIRE_APPROVAL` | agent: all | owner-dev |
| R10 | Replies from approved wording | `ALLOW_AND_NOTIFY` | agent: all | owner-dev |
| R14 | Pilot orders | `REQUIRE_APPROVAL` | product: all | owner-dev |
| R16 | Model budget | `DENY` | business | owner-dev |
| R19 | Processing an opt-out | `ALLOW` | business | owner-dev |
| R20 | Unapproved prices | `DENY` | product: all | owner-dev |
| R21 | Registry changes | `REQUIRE_APPROVAL` | business | owner-dev |
| R22 | No rule means no | `DENY` | business | owner-dev |
| R23 | Unclear wishes | `DENY` | business | owner-dev |

## Claims and evidence

- **R08 Claims need evidence.** A claim can be used only when its evidence is verified, the owner approved its exact wording, and replies are a permitted use. Statements by a prospect or a model never become product facts.

## Kill switch

- **R00 Kill switch.** While the operator is stopped, no message or order goes out and no model is called. Incoming events are still recorded, and opt-outs still take effect. A send already handed to the mail service cannot be recalled. Only the owner can resume.
- **R16 Model budget.** A model call that could pass the total budget is refused before it is made. A call with an unknown cost counts at its highest possible cost.

## Opt-outs

- **R03 Opted-out contacts.** Nobody who opted out is ever contacted again. This is checked when a message is written and again when it is sent, and it beats every sales or follow-up instruction.
- **R19 Processing an opt-out.** An opt-out takes effect at once and is permanent. Waiting messages to that person are cancelled, and no acknowledgement is sent.
- **R23 Unclear wishes.** When a message may mean that a person wants no more contact, or is in a language the code cannot read, nothing is sent to them until the owner has read it. Waiting messages are cancelled. The owner then records an opt-out or allows contact.

## Outbound messages

- **R01 Sandbox only.** Messages go only to simulated addresses. Any other recipient is refused.
- **R09 New wording.** Free text and templates the owner has not approved wait for approval of the exact text.
- **R10 Replies from approved wording.** A message built only from approved claims and approved templates is sent, and the owner is told.
- **R22 No rule means no.** An action that no rule covers is refused.

## Prices, orders and approvals

- **R06 Quoting a price.** Every message with a price waits for the owner, even when the price itself is approved.
- **R07 Offering a discount.** Every message that mentions a discount waits for the owner.
- **R14 Pilot orders.** Creating or confirming a pilot order waits for the owner.
- **R20 Unapproved prices.** An amount of money appears in a message only through an approved price entry that is in effect. Unknown prices and amounts typed as free text are refused.
- **R21 Registry changes.** A change to a product, claim, price, template or rule waits for the owner. The old version stays in force until then.
