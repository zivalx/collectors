# Form 4 fixtures

Recorded from SEC EDGAR on 2026-11-25 (filings dated 2026-11-24), trimmed: owner addresses removed,
footnotes shortened, remarks replaced, and the AMZN filing cut to five non-derivative rows and one
derivative row. Values are otherwise as filed.

| File | Accession | Covers |
|------|-----------|--------|
| `form4_buy_director_multi_owner.xml` | 0001213900-26-123678 (MNR) | director + 10% owner open-market buy, two joint owners, holdings rows |
| `form4_buy_other_owner_group.xml` | 0000905148-26-005172 (MNTS) | buy by "member of 10% owner group" (relationship `other`), indirect |
| `form4a_sale_10b5_1.xml` | 0001193125-26-475251 (PB) | 4/A amendment, director sales, `aff10b5One=true` |
| `form4_multirow_officer.xml` | 0001018724-26-000058 (AMZN) | officer, option exercises (M, price 0) and sales, derivative table |
| `form4_derived_edge_cases.xml` | derived from the MNR filing | hand-edited: old schema without `aff10b5One`, 10b5-1 stated in a footnote, footnote-only price, missing price, malformed row |
| `efts_form4_search.json` | full-text search page | the four real filings' search hits (`_id` = `accession:xml file`) |

# Company figures and submissions

Invented values in the shape of `data.sec.gov` on 2026-12-31.

| File | Covers |
|------|--------|
| `companyfacts_small.json` | three taxonomies, a balance-sheet item, one period filed twice |
| `submissions_small.json` | company fields, recent filings as columns, one older page named |
| `submissions_older_small.json` | an older page: the columns at the top level |
