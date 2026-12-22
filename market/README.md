# Market (simulation data)

Data for the simulated sales market and the Sim Hours world. **No application code lives here**,
and `src/` never imports from this folder.

| Folder | Holds |
|---|---|
| `world/` | Exported Sim Hours world and scenario definitions (once they are final) |
| `prospects/` | Simulated prospect persona definitions |

The persona simulator code will be a separate tool, so it stays out of the operator package.
