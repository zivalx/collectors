# Congress trades fixtures

## House (recorded from the Clerk on 2026-11-26, unchanged unless noted)

| File | Source | Covers |
|------|--------|--------|
| `house_index_2026FD_excerpt.xml` | `2026FD.zip` → `2026FD.xml`, 8 of 1879 `<Member>` entries kept as-is | PTRs (`P`, electronic `2…` and paper `9…` DocIDs), one January PTR (outside a 90-day window), non-PTR types `W`/`C` |
| `house_ptr_20035811.pdf` | PTR PDF, Rep. Byron Donalds, filed 2026-11-16 | two pages, purchases with tickers, spouse/self owners, `(TICKER)` / `[ST]` wrapped onto the next line |
| `house_ptr_paper_9116361.pdf` | PTR PDF, Rep. Tony Wied (paper filing) | scanned image: no extractable text → stored `unparsed` |
| `house_ptr_20036844.txt` | pypdf 7.1.1 text of PTR 20036844 (Rep. Thomas H. Kean Jr) | a row whose label lines fall on the next page, a bond on one line with its anchor, descriptions, investment-vehicle section after the table |
| `house_ptr_20036875.txt` | pypdf 7.1.1 text of PTR 20036875 (Rep. Kevin Hern) | three pages, joint owner, municipal bond with dates inside the asset name, corporate note with a description |

The `.txt` files keep pypdf's NUL characters (the grey label letters come out as `F\0\0\0 S\0\0: New`).

## Senate (constructed, fictional names)

`efdsearch.senate.gov` answered every automated request from the development network with an Akamai
"Access Denied" 403 (even `robots.txt`), so nothing could be recorded. These files follow the
site's documented layout (agreement form with `csrfmiddlewaretoken` + `prohibition_agreement`, the
DataTables JSON of `/search/report/data/`, the PTR table columns `# | Transaction Date | Owner |
Ticker | Asset Name | Asset Type | Type | Amount | Comment`) with fictional members and trades.
Re-record them from a network the site accepts before relying on the Senate parser.

| File | Covers |
|------|--------|
| `senate_landing.html` | agreement form |
| `senate_search_page.json` | two electronic PTRs and one paper PTR |
| `senate_ptr_electronic.html` | purchase, partial sale, stock option with option details, bond without ticker, malformed date, ETF under "Other Securities" with an "Over" amount |
