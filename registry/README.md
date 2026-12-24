# Registry

Configuration-driven business data, checked against `schemas/` at load time and versioned.
Adding a product, rule or agent should need no change in `src/`.

| Folder | Holds |
|---|---|
| `schemas/` | JSON Schemas for each entry type |
| `owners/` | The one owner, who approves changes, and the goal (measure set; target, period and deadline not yet) |
| `products/` | Description, capabilities (each citing claims), limits, delivery channel |
| `claims/` | Exact wording, evidence files with hashes, evidence and approval status, limits |
| `pricing/` | Prices. An unset price is `null` with status `unknown`, and cannot be quoted |
| `rules/` | One decision per policy check. Data can tighten a rule but never loosen it past the floor in code |
| `templates/` | Fixed message wording, each with an approval status |
| `agents/` | One record per specialist: instructions, context recipes, budgets, what it may ask for |

**How a change takes effect.** On the first start these files become version 1 in the database.
After that, an edited file is only a *proposal*: it appears in `fieldline approvals`, and the old
version stays in force until the owner approves it. After an edit, run `fieldline render-docs`.

**Approving wording or a price** is the owner's decision alone: set `approval_status: approved`
in the file (and, for a price, the amount, currency and effective date).
