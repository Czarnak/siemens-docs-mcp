# Security advisory check

Date: 2026-12-26
Status: approved.

## Why

"Which security advisories apply to this hardware and firmware, and what fixes them?" For one device or a
project's whole hardware list. Off by default: while it is off, agents do not see the tool and nothing is downloaded.

## Contract

`check_advisories(devices)` with 1 to 100 entries of `product` and an optional `firmware`.

- **One device:** every advisory with score, CVEs, fix, workaround and link, and the update that resolves the most.
- **Several devices:** one row each, worst first.
- **Firmware given as "2.9"** (as TIA Portal shows it) means any patch of 2.9, so an advisory for `<2.9.9` "may apply".
- It never calls a device safe.

## Approaches

1. **Local index (chosen).** Every advisory is read once (898 files, 32 MB) and cut down to about 4 MB. Later only
   new and changed ones are downloaded.
2. **Filter the online list, then open the likely files.** Nothing is stored, but the titles leave out products:
   "S7-1500" finds 9 of the 16 advisories that list the article number 6ES7515-2AM02-0AB0.
3. **The official Siemens server.** It opens a known advisory, but cannot search by product or firmware.

JSON instead of SQLite for the index: the whole file loads in about 0.1 s, and it is easy to inspect.

## Matching

Only 201 of 898 advisories list article numbers. The rest name a product or a family.

| Match | Rule |
| --- | --- |
| Article number | The advisory lists it. This beats a family entry in the same advisory. |
| Family | All words of the family's name are in the product's name. SIPLUS variants, ET 200 CPUs and generations ("V6 and below") are handled. |
| Product name | All words of the given name are in the advisory's product name. Shown as possible. |

A product that no advisory lists gets its name from the product catalog. Affected status is read per vulnerability,
because an advisory can be fixed for some of them and open for others (SSA-232418). Version ranges that hold more than
versions, about 3%, are listed under "Check by hand".

## Not included

Network scans, reading TIA projects, alerts, other vendors, and plural family names such as "Comfort Panels" when
only an article number is given.
