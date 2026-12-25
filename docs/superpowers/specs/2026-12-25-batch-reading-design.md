# Batch reading

Date: 2026-12-25
Status: proposed; reviewed together with the implementation in the same pull request.
Roadmap: [milestone 4](../plans/2026-11-01-llm-efficiency-roadmap.md#4-batch-reading).

## Why

An agent often needs a few related pages: a class, its members and an example. Parallel `read_page`
calls already work and take no longer, because requests to a host are throttled either way. The gain is
fewer round trips, and one size budget for the group instead of one per page.

## Contract

`read_page(url=[...])` takes 1-10 references, compact or reader URLs, from any allowed host. A single
string behaves as before, and so does a list of one. `section`, `mode` and `reference_format` apply to
every page.

- **Order.** Pages come back in the order given, separated by `---`, each with its usual header.
  A reference repeated in the list is read once.
- **Budget.** `max_chars` covers the text of all pages together, at least 1000 per page. As for a single
  page, headers, continuation lines and error lines are not counted, and outlines are never cut.
- **Sharing.** Shortest page first, each page gets an equal share of what is left. Short pages come back
  whole, and what they do not use goes to the long ones.
- **Continuation.** A cut page ends with
  `[truncated — call again with url="tia:…", offset=N]`. `offset` with several pages is an error.
  If the cut was inside a block that fits in the next call, that block is repeated whole, as with any
  change of `max_chars`.
- **Failures.** A page that cannot be read keeps its place: its header holds the reference as given,
  followed by `[not read — reason]`. The call is an error only when every page fails. After a network
  error, the remaining pages on that host are skipped, since each would wait for the same timeout.
- **Throttling.** Pages are read one after another through the existing per-host clients.

## Approaches

1. **`url` also takes a list (chosen).** One parameter, nothing to combine wrongly, existing calls
   unchanged.
2. **A second parameter `urls`.** Needs rules for passing both or neither, and `url` could no longer be
   marked as required in the schema.
3. **A new tool `read_pages`.** Repeats every reading parameter and its description, which every client
   pays for on every turn. The roadmap keeps four tools.

For the budget, filling pages in order until it runs out is simpler, but one long page first would leave
nothing for the others. A fixed equal split wastes what short pages do not need.

## Not included

A different `section` or `mode` per page, and continuing several pages in one call. Both need a list of
objects as input; separate calls cover them.
