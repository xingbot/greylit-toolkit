# Funding ties: coding guide (DRAFT, for the team to edit)

A **tie** links one researcher to one funder for a span of years. The file
is a spreadsheet with one row per tie. It is research data about named
people: keep it out of this (public) repository.

Workflow:

```bash
greylit ties seed histories.jsonl --arms arms.csv --identity identity.csv --out ties.xlsx   # proposals
# ... team codes and checks rows in ties.xlsx ...
greylit ties check ties.xlsx                                       # checkpoint report
greylit panel build ... --ties ties.xlsx                           # refuses unless the check passes
```

## Columns

| column | what goes in it |
|---|---|
| `tie_id` | Leave as is; new rows can be left blank (numbered on load). |
| `researcher_id` | Dimensions researcher ID (`ur.…`). Required for a confirmed row. |
| `name` | For reading only. |
| `funder` | A registry key (`coefficient_giving`, `cea`, `sff`, `ea_funds`, `longview`, `good_ventures`, `sentinelbio`, `fli`) or a funder's name; known names are normalised (Open Philanthropy = Coefficient Giving). |
| `tie_type` | `stated`, `institutional` or `network` (below). |
| `via` | The lab, organisation or programme the tie runs through (institutional and network ties). |
| `role` | The researcher's role there (student, staff scientist, president, fellow, …). |
| `start_year`, `end_year` | Years the tie was active. Blank `end_year` = still active. Blank `start_year` = undatable: not allowed on a confirmed row. |
| `confidence` | `high` (or blank) or `low`. Use `low` when the evidence supports the connection only in part, e.g. a later role is documented but nothing shows a tie in the earlier years. Main measures use high-confidence ties; `tie_any_incl_low` adds the low ones. |
| `evidence` | A quotation or a one-line summary of what shows the tie. |
| `source_type` | `paper`, `web`, `cv`, `linkedin`, `interview`, `grants_db`, `other`. |
| `source` | DOI, URL, or interview ID. |
| `pub_id` | Papers the tie was read from (seeded rows). |
| `proposed_by` | How the row arose: `auto: initials after funder`, `auto: subject of statement`, `auto: funder named, no author identified`, or a person. Rows of the last kind are seeded as `institutional` with no researcher; `notes` lists the study researchers on the paper. |
| `coder` | Initials of the person who verified the row against its source. |
| `checked_by` | Initials of a **different** person who checked it. |
| `check` | `confirmed`, `rejected` or `revise`. |
| `notes` | Anything else. |

## Tie types

- **stated**: a paper's acknowledgement or funding statement names the funder as
  supporting this researcher or their work on that paper.
- **institutional**: the researcher worked in, studied at, or held a role in a
  lab or organisation the funder supported *at the time*, without the support
  being stated for them personally. Name the lab or organisation in `via`.
- **network**: a personal or community tie to the funder's world (e.g. leading
  an effective-altruism group; a programme run by the funder's grantees) with no
  funding of the researcher's own work.

Analyses use `stated` alone as the strict definition and all three as the broad
one.

## Rules

1. Date every tie from evidence, not inference from a later role. A 2023 job
   does not make a 2020 paper tied; record such a connection, if at all, with
   `confidence` = `low`, which keeps it out of the main measures.
2. One row per researcher, funder, tie type and continuous span. A new role or
   a gap starts a new row.
3. Seeded `stated` rows: check that the sentence ties *this* researcher to *this*
   funder (statements listing many funders and initials are where the seeder
   errs). Reject, don't edit, a wrong assignment; add a new row if the right
   person is someone else.
4. Rows with no researcher (`funder named, no author identified`, seeded as
   `institutional`): assign them to each study researcher who was in the
   funded department, lab or centre that year (one row each; copy the row and
   leave `tie_id` blank), or reject.
5. Coder and checker must differ. `revise` sends a row back to its coder.
