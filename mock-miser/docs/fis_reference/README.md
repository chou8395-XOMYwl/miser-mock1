# FIS Miser reference data (RCIF)

A knowledge base built from the public FIS Miser help, RCIF section
(`https://secure.fidelityifs.com/miserhelp/MISERhelp_Hub/`). It describes Miser's customer
**fields and screens**. It does not describe the DMSII audit-record envelope; that is Unisys's
format (see `docs/DMSII_SPEC.md` §4).

> **Licensing:** this is derived from FIS documentation. Confirm with the engagement lead that it
> may live in a repository the client can see before committing it.

| File | One row per | Key columns |
|---|---|---|
| `datasets.csv` | RCIF dataset (18) | prefix, title, page |
| `fields.csv` | dataset field (614) | dataset, name, number, occurs, size, type, changeable, history, description, bi_table, bi_field |
| `transactions.csv` | RCIF transaction (78) | code, name, app_codes, keys, txn_type, modes, description |
| `transaction_fields.csv` | screen field on a transaction (842) | code, index, screen_label, db_fields, input_field, requirement, size, type, description |
| `KB_SUMMARY.md` | — | dataset counts, CFM length estimate, PII candidates, test-transaction field maps |

**Reading the columns**
- `number` is the FIS field number, e.g. `CFM-FIRST-NAME (60)`. Keys often have none.
- `size` / `type`: `40 AN` is 40 alphanumeric characters; `12 N` is a 12-digit number;
  `3,2 N` is 3 whole and 2 decimal digits. How N fields are stored on disk (packed or one digit
  per byte) is not documented here.
- `occurs` comes from names like `CFM-LINE{1-4}` (4 occurrences).
- In `transaction_fields.csv`, `db_fields` is the database field a screen input fills and
  `input_field` is the screen's own field (`ICF-*`). Some pages have no index numbers, so
  `index` can be blank. Rows without `db_fields` are screen controls.

**Known gaps:** field order and byte offsets are not on the site (they come from the CFM DASDL
or copybook). Seven transactions have no field rows, all checked against the live pages: five
are overview pages (NC(x), CM(x), CC(x), CR(x) and the general CIQ page), MA2 is documented as
the same screen as MAM, and PRE has no screen fields (its only input is the reason code, the
number of CIF numbers to preallocate, 1–50, with no documented size).

**Regenerate**

```bash
python scripts/fis_kb/scrape.py        # uses the page cache in %TEMP%/fiskb/raw (FISKB_CACHE)
python scripts/fis_kb/summarize.py
```

The scraper fetches one page at a time with a short delay and caches raw pages outside the
repository.
