# Registry

Configuration-driven business data, checked against `schemas/` at load time and versioned.
Adding a product, rule or agent should need no change in `src/`.

| Folder | Holds |
|---|---|
| `schemas/` | JSON Schemas for each entry type |
| `owners/` | The owner record: goals, limits, approval preferences |
| `products/` | Product entries: claims with evidence paths, prices, channel, fit signals, limits |
| `agents/` | Agent records: role, model, tools, tiers, context recipe, triggers |
| `rules/` | Owner rules as parameterised instances of known rule *kinds* |
| `templates/` | Message templates, each with an approval status |

Empty until the registry components are built. No unfinished interim content is copied in.
