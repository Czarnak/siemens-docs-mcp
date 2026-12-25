# Product datasheets

Date: 2026-12-25
Status: source (official server) agreed; details reviewed together with the implementation.

## Why

Work often starts with hardware: ratings, currents, dimensions. The official Siemens MCP server covers this,
but brings 12 other tools, most of them about marketing content. We offer only the datasheet lookup.

## Contract

`read_datasheet(product, section=None)`

- **Article number** (`6ES7131-6BF01-0BA0`, also with spaces): the datasheet as short lines grouped by section.
  `section` keeps sections whose name contains the text. Above 20,000 characters the text stops between two
  sections and names the rest.
- **Description or partial number:** up to 10 matching articles.
- **PDF-only product:** the text of the PDF as `name | value` lines, with a note to check important values.
  If the PDF cannot be read, the answer still holds its link.
- **No data:** the answer says so, so that the agent does not guess.

## Approaches

1. **Official server (chosen).** `mcp.siemens.com` is public, needs no key, and offers each tool as a plain
   POST request. We depend on it staying online; the other tools do not.
2. **Siemens' datasheet service directly.** One step fewer, but it rejects unknown callers, so our requests
   would have to pose as SiePortal. PDF links from the official server are opened exactly as received.
3. **No tool.** Users would install the official server with all its tools.

## Reading the PDFs

The drive and motor datasheets have two columns. `pypdf` keeps the horizontal position of every word. We find where the
right-hand column starts, read one column after the other, and join values that span several lines with the
name they belong to. `pypdf` is pure Python with a BSD license.

## Not included

Several products per call, prices and availability, and manuals that exist only on Siemens' support site,
which rejects automated requests.
