# LinkedIn alert hit-rate check: raw report

- Alert jobs (distinct LinkedIn job ids): 1188, at 581 company names
- Date range: 2026-09-03 to 2026-12-11
- Alert queries: {'staff software engineer': 239, 'unknown': 196, 'lead data architect': 191, 'senior software engineer': 173, 'data engineer': 163, 'data architect': 115, 'senior data architect': 111}
- Relevant (role-search roles, NYC or US-remote): 704 jobs at 348 companies
- Architect titles in NYC or US-remote (not a role-search role): 157 jobs at 108 companies
- Overrides: {'Hinge': 'dating app; hinge-health is Hinge Health', 'LinkedIn': 'LinkedIn does not hire on Lever', 'Confidential': "LinkedIn's placeholder for a hidden employer"}

## All alert companies (581)

| bucket | companies |
|---|---|
| supported | 213 |
| supported, slug only | 35 |
| unsupported | 62 |
| unresolved | 271 |

- Distinct supported boards: 212; already in role search: 113; missed: 99; missed with relevant postings on the board now: 58 (212 postings)
- By ATS: {'ashby': 109, 'greenhouse': 99, 'workday': 42, 'lever': 5, 'workable': 5, 'rippling': 3, 'gem': 3, 'icims': 3, 'oracle': 2, 'personio': 1, 'dover': 1, 'smartrecruiters': 1, 'pinpoint': 1}
- Missed boards' size: median 18, under 20 postings: 55, empty: 0

## Companies with a relevant alert job (348)

| bucket | companies |
|---|---|
| supported | 168 |
| supported, slug only | 21 |
| unsupported | 36 |
| unresolved | 123 |

- Distinct supported boards: 167; already in role search: 99; missed: 68; missed with relevant postings on the board now: 49 (198 postings)
- By ATS: {'ashby': 82, 'greenhouse': 82, 'workday': 22, 'lever': 4, 'workable': 4, 'rippling': 2, 'gem': 2, 'oracle': 2, 'personio': 1, 'dover': 1, 'smartrecruiters': 1, 'pinpoint': 1}
- Missed boards' size: median 19, under 20 postings: 35, empty: 0

## Companies with an architect alert job (108)

| bucket | companies |
|---|---|
| supported | 14 |
| supported, slug only | 2 |
| unsupported | 20 |
| unresolved | 72 |

- Distinct supported boards: 14; already in role search: 8; missed: 6; missed with relevant postings on the board now: 3 (33 postings)
- By ATS: {'workday': 14, 'greenhouse': 12, 'icims': 3, 'ashby': 2, 'oracle': 2, 'workable': 1}
- Missed boards' size: median 249, under 20 postings: 2, empty: 0

## Alert jobs by where their company is

| bucket | all jobs | relevant jobs |
|---|---|---|
| supported, in role search | 331 | 267 |
| supported, missed by role search | 194 | 143 |
| supported, slug only | 58 | 30 |
| unresolved | 449 | 196 |
| unsupported | 156 | 68 |

Unresolved reasons: {'own site or no ATS host': 236, 'override: LinkedIn does not hire on Lever': 1, 'search hit ashby/whatnot, board gone': 1, 'only job boards in results': 31, 'override: dating app; hinge-health is Hinge Health': 1, "override: LinkedIn's placeholder for a hidden employer": 1}
