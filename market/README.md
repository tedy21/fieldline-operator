# Market (simulation data)

Data for the simulated sales market and the Sim Hours world. **No application code lives here**,
and `src/` never imports from this folder.

| Folder | Holds |
|---|---|
| `world/` | Exported Sim Hours world and scenario definitions (once they are final) |
| `prospects/` | Simulated prospect persona definitions |
| `local-world/` | Scenarios and wording of the [local world](../docs/local-world.md). Synthetic |
| `owner-script.yaml` | What the simulated owner changes during the sales weeks |

The simulators are in `evals/fieldline_evals/` and `evals/fieldline_world/`, outside the operator package. In `prospects/`,
`teams`, `heldout` and `conditions` are frozen: `evals/run.py` refuses to run if they change.
