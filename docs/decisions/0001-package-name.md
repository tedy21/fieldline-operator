# 0001: Import package is `fieldline_operator`, not `operator`

- Status: accepted
- Date: 2026-12-22

## Context

The planning notes sketched the package as `src/operator/`. `operator` is a Python standard
library module that many stdlib modules import, including `collections`, `functools` and
`dataclasses`. A top-level package with the same name hides it whenever `src/` comes first on
the import path, and that breaks the interpreter in confusing ways.

## Decision

The distribution is named `fieldline-operator` and the import package `fieldline_operator`.

## Consequences

Plan references to `operator.<x>` map to `fieldline_operator.<x>`. The package names in the plan
are also adjusted: `store` becomes `persistence`, `events` and `outbox` become `messaging`,
`trace` becomes `observability`, and `services/` is split into `ports/` (interfaces) and
`adapters/` (implementations).
