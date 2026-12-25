# 0012: Token budgets, and shortening without a model

**Status:** proposed. **Date:** 25 Dec 2026.

## Context

A conversation of 400 messages made a prompt of some 39 000 tokens. From about 160 messages on, the oldest facts
were left out and no check noticed ([baseline](../context-management-baseline.md)).

## Decision

1. Everything that would be sent is measured in tokens, by the assembler and again by the gateway.
2. Long conversations are shortened by picking sentences, never by writing new ones.
3. A summary is untrusted, names its sources, and decides nothing.
4. The tokenizer is a plug. Until a model is chosen, an estimate with a margin stands in.

## Rejected

- **A summary written by a model:** it can invent, it costs, and an order in an old message could be reworded into
  a fact. Checking it would need the same code that now does the work.
- **A vector database:** one person's messages are few and are read by id. Rare words find an old sentence well enough.
- **Keeping only what the patterns read:** tried first. It lost most facts in unusual wording.
- **A fixed size for the labels of a message:** real ids are a little longer, and then the oldest message is dropped again.

## Consequences

- Prompts stop growing. Short conversations cost a little more, because replies now see recent messages and a summary.
- Facts can still be missed when nothing about their words is unusual. They stay stored, but no agent sees them.
- Shortening takes time that grows with the conversation: see the report.
- Migration 0010 adds a table and three columns. Older code cannot open an upgraded database.
- The section budgets in characters stay as a second limit.
