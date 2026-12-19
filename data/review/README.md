# Catalog data and provenance

The [active catalog configuration](../catalog/active.json) selects the university evidence snapshot. The directory also uses the reduced CS Grad candidate index and [community tracker snapshot](../community/csgrad_tracker_v1.json) for program discovery and preliminary facts. Reporting scope, attribution, and upstream identifiers accompany those records.

To rebuild the community tracker snapshot from the pinned source file, run `python -m scripts.build_community --input work/csgrad-school-list.json`. The application uses the bundled snapshot on a clean checkout.

## Candidate metadata attribution

Source: **CS Grad contributors**, [project](https://csgrad.com/), [pinned tracker JSON](https://raw.githubusercontent.com/csms-apply/csgrad/a60f321365c0f00594e4d593de6f0383428bd59d/src/lib/tracker/school-list.json), commit `a60f321365c0f00594e4d593de6f0383428bd59d`. Upstream generated date: 2026-10-25; intake: Fall 2027. Original JSON SHA-256: `793b4685a323229b99ec39783ca0bb388c2870551e9ee05b6b66b357a31d4ffb`.

The project homepage displays **CC BY-NC-SA 4.0**, checked again on 2026-11-19. The reduced candidate index and its candidate-derived report metadata retain attribution and the [CC BY-NC-SA 4.0 notice](https://creativecommons.org/licenses/by-nc-sa/4.0/). Changes: reduction to identity leads/review flags, independent screening and explicit catalog links; no source risk labels are mapped to personalized tiers. This data notice does not change the license of application code or university pages. No restricted CS Grad DataPoints content is accessed or redistributed.

## Admissions DataPoints attribution

`admission_history_aggregates.json` adapts applicant-reported decisions from [OpenCS DataPoints](https://opencs.app/datapoints/), by Open CS Application contributors, under [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/). GradMatch matches program identities, deduplicates reports and publishes counts by GPA band. The published counts omit groups with fewer than five decisions.

`opencs_program_grades.json` adapts [OpenCS program categories](https://opencs.app/grade/) by Open CS Application contributors under [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/). The snapshot links 68 listed programs to maintained GradMatch IDs and leaves out special groupings and ambiguous matches. It derives its categories from the [pinned OpenCS source file](https://github.com/opencsapp/opencsapp.github.io/blob/d3e4bc3e260a1a4039bb73812c95a9826573fc16/programs_list.yml). The [OpenCS guide](https://opencs.app/guide/) describes the categories as community judgments about admission difficulty for applicants with undergraduate degrees from mainland China.

## Offline reproduction

```powershell
.\.venv\Scripts\python.exe -m scripts.audit_catalog
.\.venv\Scripts\python.exe -m scripts.verify_m61
```

Both use bundled public inputs and make no model/network request. A local full-file/database cross-check is available when the original import material exists:

```powershell
.\.venv\Scripts\python.exe -m scripts.audit_catalog --original-tracker work/csgrad-school-list.json --candidate-database work/csgrad_candidates.db
```

The full source JSON and candidate SQLite are optional local material, not requirements for a clean checkout. Their checks are explicitly marked `not_supplied` when absent; the bundled reduced snapshot remains traceable to its pinned source. Reports go to fresh ignored `work/m61/<id>/` directories and never replace prior attempts or either database.
