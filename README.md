# Siemens Docs MCP

An MCP server that lets an AI assistant search and read Siemens documentation live — any publication on `docs.tia.siemens.cloud` (TIA Portal, STEP 7, WinCC Unified, Openness, …) and `docs.industrial-operations-x.siemens.cloud` (Industrial Operations X) — look up product datasheets, and check devices against Siemens' security advisories, plus a CLI that exports a whole publication to a tree of Markdown files.

Built to solve the problem of documentation portals that only offer low-quality PDF exports or JavaScript-rendered web views, making the content difficult to search, reference, or feed to AI tools.

---

## Installation

### Recommended: uv

[uv](https://docs.astral.sh/uv/) installs the server in a place of its own and brings a suitable Python along if you
have none. On Windows, open PowerShell:

1. Install uv, then close PowerShell and open it again:

   ```powershell
   winget install --id=astral-sh.uv -e
   ```

   For macOS, Linux and other ways, see [Installing uv](https://docs.astral.sh/uv/getting-started/installation/).

2. Install the server:

   ```powershell
   uv tool install siemens-docs-mcp
   uv tool update-shell
   ```

   The second line makes sure that your terminal finds the installed programs. Close PowerShell and open it again.

3. Add the server to your AI agents:

   ```powershell
   siemens-docs-setup
   ```

   It looks for Claude Code, Claude Desktop, Codex, GitHub Copilot and Antigravity, lets you tick the ones you want, and
   shows what it will change before it changes anything. See [Setting up agents](#setting-up-agents).

**Updating:** close all agents first, because Windows cannot replace a program that is running. Then run
`uv tool upgrade siemens-docs-mcp`. The path stays the same, so there is no need to run the setup again.

**Why not `uvx`?** `uvx siemens-docs-mcp` is good for trying the server without installing it. It keeps its copies in
uv's cache, which grows with new versions until you clean it with `uv cache prune`.

### pip

```bash
pip install siemens-docs-mcp
siemens-docs-setup
```

Requires Python 3.11.5+. Either way you get three commands: `siemens-docs-mcp` (the MCP server), `siemens-docs-setup`
(adds the server to your agents) and `siemens-docs-export` (the Markdown exporter).

### From source

```bash
git clone https://github.com/Czarnak/siemens-docs-mcp
cd siemens-docs-mcp
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e .
# development (pytest, ruff, pip-audit; needs pip >= 25.1):
pip install -e . --group dev
```

---

## MCP server

The server speaks MCP over stdio.

### Setting up agents

`siemens-docs-setup` writes the full path of the installed server into the config of each agent you tick, so the agent
finds it even when your terminal does not:

| Agent | What is changed |
|-------|-----------------|
| Claude Code | Your user settings, through `claude mcp add` |
| Claude Desktop | `claude_desktop_config.json` |
| Codex | `~/.codex/config.toml` |
| GitHub Copilot (VS Code, Copilot CLI) | `~/.copilot/mcp-config.json` |
| Antigravity | `~/.gemini/config/mcp_config.json` |

Only the `siemens-docs` entry is added or updated. Settings you made in it, such as `SIEMENS_DOCS_VERSION`, stay, and so
do your other servers. Before a config file is changed, a copy is saved next to it, ending in `.siemens-docs-backup`. A
file with errors in it is left alone. Restart the agent afterwards; Claude Desktop has to be quit completely.

**With the [totally-integrated-claude](https://github.com/Czarnak/totally-integrated-claude) plugin:** the plugin brings
its own copy of this server. If setup finds that copy in Claude Code or Copilot CLI, it asks whether to turn it off, so
that only the installed one runs, and tells you how to turn it on again. In Copilot the installed server is then called
`siemens-docs-local`, because a plugin's server replaces one of the same name. Run setup again if you add the plugin later.

At the end, the command prints the config for agents that it does not know. Most of them take this form:

```json
{
  "mcpServers": {
    "siemens-docs": {
      "command": "C:\\Users\\you\\.local\\bin\\siemens-docs-mcp.exe",
      "args": []
    }
  }
}
```

| Option | Effect |
|--------|--------|
| `--print` | Only print the config. |
| `--agent NAME` | Set up this agent instead of asking which. Can be repeated: `claude-code`, `claude-desktop`, `codex`, `copilot`, `antigravity`. |
| `--advisories` | Also turn on the [security advisory check](#security-advisories), without asking about it. |
| `--yes` | Ask nothing. Without `--agent`, every agent that was found is set up. A plugin's copy of the server is turned off. |

To change a setting, add it as `"env": {"SIEMENS_DOCS_LOCALE": "de-DE"}` next to `command`. In Claude Code you can also add
the server yourself: `claude mcp add siemens-docs --scope user -e SIEMENS_DOCS_LOCALE=de-DE -- <path>`, with the path that
`siemens-docs-setup --print` shows. From a source checkout, the path is `<repo>/.venv/Scripts/siemens-docs-mcp.exe`
(Linux and macOS: `<repo>/.venv/bin/siemens-docs-mcp`).

### Tools and settings

Tools:

| Tool                | Purpose                                                                   |
|---------------------|---------------------------------------------------------------------------|
| `search_docs`       | Full-text search (filter by `product`, `version`, `locale`, `host`, or limit to one publication or topic subtree with `scope`). |
| `read_page`         | Read one page, or up to 10 in one call, as Markdown: outline, sections by heading or number, code only, pictures by number; page through with `offset`. |
| `get_toc`           | Table of contents of a publication or of the subtree under a topic reference. |
| `list_publications` | List publications, 50 per call (`offset` continues); discover valid `product` / `version` values. |
| `read_datasheet`    | Technical data of a hardware product by article number (`product`), optionally only one `section`; a description returns matching article numbers. |
| `check_advisories`  | Security advisories for up to 100 `devices`, each with a `product` and optionally its `firmware`. Off by default, see [Security advisories](#security-advisories). |

The four documentation tools emit compact references by default. Publication references use
`<prefix>:<mapId>`; topic references use `<prefix>:<mapId>/<contentId>`, for example
`tia:MyPublication/MyTopic`. Stable prefixes `tia` and `iox` identify
`docs.tia.siemens.cloud` and `docs.industrial-operations-x.siemens.cloud`.
Additional allowed hosts use their full hostname as the prefix; full hostnames
also work for the built-in hosts. Prefixes are case-insensitive; IDs retain case.

Pass a compact reference or any reader URL returned by a tool (or copied from the
browser) in the unchanged `url` argument: `read_page(url="tia:MyPublication/MyTopic")`
or `get_toc(url="tia:MyPublication")`. Set `reference_format="url"` on any tool to
emit full reader URLs. In `read_page` bodies, links to other topics on the same host
(`https://<host>/r/<mapId>/<contentId>`) become compact references too (or stay full
URLs with `reference_format="url"`). Links between manuals
(`https://<host>/access?ft:baseId=…` or `ft:clusterId=…`) usually name no version, so `read_page`
looks them up and points them to the same version as the page being read. This takes one
extra request on most pages that have them, and results are cached; a link with no page in
that version keeps its original URL. Other links are unchanged. Exported Markdown
is not affected. The CLI continues to use reader URLs in its configuration;
compact references are an MCP tool interface.

The server also sends the assistant short instructions on searching and reading well, so you
do not have to explain this in your prompts. The same rules help when you write a query yourself:

- Use a few keywords, not a full question. Any unquoted word can match, so extra words add noise.
- Put exact names, error codes and phrases in double quotes. `TCON "80C8"` finds only pages
  that contain `80C8`; without the quotes, pages that only mention `TCON` match too.
- Each result shows the newest version of a page. Set `version` to get only one version, or
  search inside one publication with `scope`.

When a page exists in several versions, `search_docs` shows the newest one and lists up to
three others below it, each with its own reference:

```text
1. **TON: Start on-delay timer** — FBD (S7-1200, S7-1200 G2, S7-1500) (V21.1)
   ...
   tia:MyPublication/MyTopic
   Other versions: V21 tia:OtherPublication/OtherTopic, V20 tia:OldPublication/OldTopic
```

If you work with an older version, set `SIEMENS_DOCS_VERSION`, for example to `V20`. Search
then shows that version of a page when there is one, and otherwise still the newest. It is a
preference, not a filter: pages without that version stay in the results. To see only one
version, pass `version` in the search, which also overrides the setting.

To search inside a publication or chapter you already found, pass its reference as
`scope`: `search_docs(query="GetAttribute", scope="tia:MyPublication")` or
`scope="tia:MyPublication/MyChapter"`. Host and locale then come from the scope, and
`product`/`version` must be omitted. Publication scope is filtered by the server, so
its count is exact. Topic scope keeps only hits inside the topic's subtree; it reads at
most 300 publication results, and says so when its count may be incomplete.

`product` and `version` find every spelling Siemens uses for the same thing: `V21.1` also finds
manuals labelled `21.1`, and `TIA Portal` also finds `TIAPortal`. Different versions stay apart, so
`V21` includes neither `V21.1` nor `V21 Update 1`.

To read only part of a long page, ask for its outline first:
`read_page(url="tia:MyPublication/MyTopic", mode="outline")` lists numbered headings
with their sizes. Then pass a number or heading text as `section`:
`section="Program code"` returns every "Program code" and "Program code: …" section.
`mode="code"` returns only the code blocks, each under its heading, and combines with
`section`. Long results are cut between blocks; a code block or table too large for one
part is split at a line, with its fence or header repeated. Each part ends with the exact
arguments for the next one.

Pictures appear in the page text as numbered markers, such as `[image 1]` or
`[image 2: Data flow]`; small button symbols are marked `[icon 3]`. Pass the numbers you want to see:
`read_page(url="tia:MyPublication/MyTopic", images=[1, 2])` returns those pictures instead of the
text, up to 5 per call. Numbers count through the whole page, so they are the same in every section
and mode. Your MCP client and model must support images to make use of them.

To read several pages in one call, pass a list:
`read_page(url=["tia:MyPublication/MyClass", "tia:MyPublication/MyExample"])`. `max_chars` then
covers the text of all pages together: short pages come back whole and long ones share the rest.
`section` and `mode` apply to every page. A page that cannot be read is reported in its place, and
a page that was cut ends with the arguments to continue it in a call of its own.

For hardware, `read_datasheet(product="6ES7131-6BF01-0BA0")` returns the technical data of a product, and
`section="supply voltage"` only the sections with that text in their name. If you do not know the article
number, describe the product: `read_datasheet(product="24 V power supply 10 A")` lists matching articles.
The data comes from Siemens' public MCP server, `mcp.siemens.com`, in the language of `SIEMENS_DOCS_LOCALE`
if Siemens offers it, otherwise in English. Some product families, such as SINAMICS drives and SIMOTICS motors, have
their datasheet only as a PDF. The tool then returns the text of the PDF, so check important values against the
linked file. Manuals for S7-1200, S7-1500, ET 200 and other SIMATIC devices are in the documentation: search for the article number
in double quotes.

If Siemens' servers have a fault, the tools say so instead of reporting that something does not exist. When a product
comes back without data, `read_datasheet` also asks for a product that is known to have some, to tell the two apart.

#### Security advisories

`check_advisories` tells you which [Siemens security advisories](https://www.siemens.com/cert) apply to a device, which
firmware fixes them, and what to do when there is no fix. It is off by default. To turn it on, run
`siemens-docs-setup --advisories`, or set `SIEMENS_DOCS_ADVISORIES` to `on` in the config of your agent. The copy that the
totally-integrated-claude plugin brings along needs the setting too.

```text
check_advisories(devices=[{"product": "6ES7515-2AM02-0AB0", "firmware": "2.9.7"}])
```

One device returns every advisory with its fix, workaround and link. Several devices, such as the hardware list of a
project, return a table with the worst first. Things to know:

- **Firmware:** give all parts of the version if you can. `2.9` stands for every version from 2.9 up to 2.10, so some
  advisories are then listed as "may apply". The same happens without a version.
- **Product:** use the article number. Many advisories name only a product family, such as "SIMATIC S7-1500 CPU family";
  these are found as well for most CPUs. For other devices, also try a short product name, such as `Unified Comfort Panels`.
- **No match does not mean safe.** Siemens does not name every product in the same way.

The first use downloads all advisories, about 32 MB, which can take a minute on a slow connection. Only an index of about
4 MB is kept, as `advisories.json` in the folder described below. After that, new and changed advisories are fetched once a
day, when you ask.

Environment variables:

| Variable                     | Default  | Meaning                                                          |
|------------------------------|----------|------------------------------------------------------------------|
| `SIEMENS_DOCS_HOSTS`         | (none)   | Comma-separated extra hosts, appended to the built-in two (`docs.tia.siemens.cloud`, `docs.industrial-operations-x.siemens.cloud`). |
| `SIEMENS_DOCS_LOCALE`        | `en-US`  | Default locale for search and listings.                          |
| `SIEMENS_DOCS_VERSION`       | (newest) | Version that `search_docs` shows when a page has several, e.g. `V21`. |
| `SIEMENS_DOCS_MIN_INTERVAL`  | `0.3`    | Minimum seconds between requests to a host.                      |
| `SIEMENS_DOCS_CACHE_DIR`     | (per user) | Folder for the saved publication lists and security advisories. |
| `SIEMENS_DOCS_ADVISORIES`    | `off`    | `on` adds the `check_advisories` tool.                           |

The first call ever to a host downloads its publication list, which takes a few seconds. The server then keeps
the part it needs on disk, so later sessions start without that wait. The files go to
`%LOCALAPPDATA%\siemens-docs-mcp` on Windows, `~/Library/Caches/siemens-docs-mcp` on macOS and
`~/.cache/siemens-docs-mcp` on Linux, and are safe to delete at any time.

A saved list is used as it is for a day. Up to a week old, it still answers at once while a newer one
downloads in the background for the next session, so `list_publications` can miss manuals published in the last few
days. Asking for a publication, product, version or locale that is not in the saved list fetches a current
one right away. Search results and pages always come live from Siemens. Tables of contents are cached in memory only.

---

## Markdown export (CLI)

Export a whole publication to Markdown — one file per page, folders mirroring the navigation hierarchy. Create a config with any reader URL of the publication (a topic URL exports the whole publication):

```yaml
# my_docs.yaml
name: tia_openness_v21
url: "https://docs.tia.siemens.cloud/r/en-us/v21/tia-portal-openness-api-for-automation-of-engineering-workflows"
output_dir: "output/tia_openness_v21"
```

```bash
# Preview pages without writing files
siemens-docs-export my_docs.yaml --dry-run

# Export everything
siemens-docs-export my_docs.yaml

# Export a single page (for testing output quality)
siemens-docs-export my_docs.yaml --page cybersecurity-information

# Override the output directory / verbose logging
siemens-docs-export my_docs.yaml --output /tmp/docs --verbose
```

A ready-made config lives in [`configs/`](https://github.com/Czarnak/siemens-docs-mcp/tree/main/configs) in the repository.

### Output structure

```
output/tia_openness_v21/
├── index.md                          ← root page
├── cybersecurity-information.md
├── what-s-new-in-tia-portal-openness.md
├── basics/
│   ├── basics.md
│   └── ...
├── tia-portal-openness-api/
│   ├── tia-portal-openness-object/
│   │   └── ...
│   └── ...
└── ...
```

### Configuration reference

| Key          | Required | Description                                                                 |
|--------------|----------|-----------------------------------------------------------------------------|
| `name`       | No       | Human-readable label shown in log output.                                   |
| `url`        | Yes*     | Any reader URL of the publication (resolved to its map automatically).      |
| `api_base`   | Yes*     | Legacy: root URL of the Fluidtopics instance (use with `map_id`).           |
| `map_id`     | Yes*     | Legacy: Fluidtopics map identifier (use with `api_base`).                   |
| `output_dir` | Yes      | Directory where Markdown files will be written.                             |

\* Either `url`, or `api_base` + `map_id`. If both are present, `url` wins.

---

## How it works

Fluidtopics (the platform behind both portals) exposes a REST API that the browser SPA uses internally. This package calls that API directly — no browser automation:

1. **Catalog** — `GET /api/khub/maps` lists every publication; reader URLs are resolved against it.
2. **Search** — `POST /api/khub/clustered-search` with product/version/locale filters.
3. **TOC** — `GET /api/khub/maps/{mapId}/pages` returns the navigation tree.
4. **Content** — `GET /api/khub/maps/{mapId}/topics/{contentId}/content` returns raw HTML, converted to Markdown with [markdownify](https://github.com/matthewwithanm/python-markdownify).

5. **Datasheets** — `POST https://mcp.siemens.com/tools/siemens_product_datasheet` returns the technical data; for PDF-only products, the linked PDF is read with [pypdf](https://github.com/py-pdf/pypdf).
6. **Security advisories** — `GET https://cert-portal.siemens.com/productcert/csaf/…` returns the list of advisories and each one as JSON in the CSAF format.

Requests to the documentation hosts are throttled per host and retried once on 401/403/429/5xx.

> **Note:** Only Fluidtopics-based portals are supported. Other platforms (MadCap Flare, Paligo, etc.) would need a different adapter.

---

## Development

```bash
python -m pytest -q          # offline tests
python -m pytest -m live -q  # live smoke tests against the real hosts
ruff check .
```

---

*Created with Claude AI*
