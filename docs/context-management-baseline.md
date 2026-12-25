# Context management before the upgrade

Written on 25 Dec 2026 from the code and from measurements, before anything was changed.
Numbers: `evals/context-management/results/before.json`.

| Question | Finding |
|---|---|
| Where is conversation history? | `memory_entries` in `operator.db`, scope `contact`: one row per message, append-only, with source, time said and session. The raw event is in `inbox` |
| How is context retrieved? | `ContextRetriever` is the only reader, `ContextAssembler` the only builder. A recipe per task lives in `registry/agents/` |
| Is there token counting? | Only after a call, from what the provider reports. Before a call the gateway uses the byte count to reserve **money**. No check against a model's context window |
| Is there truncation or summarization? | Section budgets in **characters**. The oldest messages are dropped whole. No summary |
| Do summaries keep their source? | There are none. Qualification records quote the message for each fact |
| Does every model call pass one boundary? | Yes: `GatewayBrain` -> `ModelGateway.complete`. The context always comes from the assembler |
| Are checkpoints used as memory? | No. `graph.db` holds ids and verdicts, never words. `operator.db` says what is true |

## What goes wrong in a long conversation

The qualification agent, first conversation of the dataset (all facts in the first 7 messages):

| Messages | Input tokens (estimate) | Messages given | Facts right |
|---|---|---|---|
| 10 | 4 908 | 10 | 4 of 4 |
| 50 | 10 995 | 50 | 4 of 4 |
| 100 | 18 671 | 100 | 4 of 4 |
| 200 | 29 917 | 159 | **0 of 4** |
| 400 | 39 387 | 158 | **0 of 4** |

1. **Facts are lost without a word.** Past about 160 messages the oldest ones fall out, and the answer check
   passes, because a fact that nobody shows cannot be missed.
2. **The prompt has no limit.** Section budgets count only the text. The labels of each item, and the list of
   what was left out, grow with the conversation.
3. **Characters mislead.** For our JSON, characters / 4 gives about half of the tokens of a real tokenizer.
4. The agent that writes replies sees neither recent messages nor the owner's decisions about this person.
5. `MAX_TASKS_PER_PROSPECT = 80` stops the work for one person for good after some 25 to 40 messages.
