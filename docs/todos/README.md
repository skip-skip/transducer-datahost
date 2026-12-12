# Dashboard TODO tickets

Feature work is tracked as small tickets under `docs/todos/`.

## Structure

- `open/` — tickets not yet completed.
- `closed/` — completed tickets (moved here when acceptance criteria pass).

## Conventions

- Filename: `NNN-short-slug.md` (ID is stable; do not renumber).
- Keep tickets small enough to review and ship independently.
- Prefer additive state migrations; do not discard existing v4 dashboard scenes.

## Ticket template

```md
# NNN - Title

- Status: open | closed
- Priority: high | medium | low
- Owner: unassigned
- Related: (docs/issues/PRs)

## Goal

## Scope

## Non-goals

## Design questions / assumptions

## Acceptance criteria

## Files likely touched

## Notes
```

## Current focus

Multi-page dashboard shell:

- `Dashboards` page = existing scene/grid workspace (current behavior).
- `Datasets` page = define named subsets of the main data-block.
