# Scientific document sources

The product technical report and research preprint are separate documents. Both derive their presentation from
the canonical CAOS Research foundational LaTeX article: native equations, section structure, ORCID, boxed
document identity, running headers and navy links. The research paper contains no chapters.

| Document | Editable source | Current publication | Repository PDF |
|---|---|---|---|
| Soft-Constraint Quadratic Programming: Twelve Implementations and Two Negative Timing Studies | [Working report source](soft-constraint-study/main.tex) | [Earlier seven-method report v0.01.003](https://doi.org/10.5281/zenodo.24122924) | [Earlier published report](soft-constraint-study/main.pdf) |
| Side-Specific Interval and Directional Group-Peak Updates: Two Negative Quadratic Programming Timing Studies | [Paper source](coupled-peak-study/main.tex) | [Research preprint v0.03.000](https://doi.org/10.5281/zenodo.24889634) | [Current published paper](coupled-peak-study/main.pdf) |

The working report covers twelve method implementations, fifty data contracts and sixteen pipeline stages.
Its expanded 266-page draft is separate from the earlier published seven-method report: the linked report PDF
is v0.01.003, not the current working draft. The current draft PDF, its exact LaTeX build receipt and the
independent adversarial review are preserved at
[working-2026-12-12](soft-constraint-study/drafts/working-2026-12-12/). The review accepts that artifact only
as a working draft; it records one minor table-float whitespace issue on page 21. Publication of the revised
technical report remains pending final product scope, scientific results and independent publication acceptance.

The 51-page research preprint develops the side-specific interval and directional group-peak updates separately,
with their derivations, algorithms, experiments and limitations. Its repository PDF is the exact independently
accepted v0.03.000 publication (861394 bytes, SHA256
`5a4e433199f70b86ae2b01d7c9fa398b60395372a4f53af8106ae2699fa70f8d`).
The immutable [published paper source](https://github.com/fsantibanezleal/CAOS_SoftQP/tree/892a469bfefa33ad3f1cbed57a98a13adffa6965/manuscripts/coupled-peak-study)
and [publication mirror receipt](coupled-peak-study/publication-v0.03.000.json) identify that version.
The [earlier paper PDF v0.02.003](coupled-peak-study/historical-publication/10.5281.zenodo.24122893.pdf)
and its original build receipt remain available as historical evidence.

Coverage maps bind requirements to distinct source sections. Primary bibliography, algorithms, physical units,
complete populations, uncertainty and unsuccessful outcomes are included. Scientific qualification and the
integrated product release remain separate gates. The documented build writes its output to an external directory.

## Build and evidence

Install a LaTeX distribution providing pdflatex, BibTeX, Latin Modern, AMS mathematics, algorithm/algpseudocode,
graphicx, booktabs, longtable, hyperref, xurl, orcidlink and fancyhdr. Install the isolated figure dependencies with
`python -m pip install -r manuscripts/shared/requirements.txt`.

`python manuscripts/shared/generate_assets.py` verifies all thirty-nine immutable evidence inputs and derives
vector PDF figures and literal tables. It performs no optimization, timing measurement or bootstrap recomputation.
All scientific prose and mathematics are editable native `.tex` sources; Python does not lay out the documents.

Set an external `CAOS_TEMP_ROOT`, then run `python manuscripts/soft-constraint-study/build.py` or
`python manuscripts/coupled-peak-study/build.py`. Alternatively supply a fresh external `--output` directory.
The compiler checks the complete content bar, distinct coverage regions and both numerical authorities, then
runs BibTeX and three to six LaTeX passes until cross-references stabilize. Warnings, unresolved references,
missing glyphs and overfull or underfull boxes are refused. The build receipt binds recursive sources,
bibliography, vector figures, coverage, evidence manifests, compiler and policy dependencies before and after build.

`python scripts/manuscript_content_bar.py . --report` displays the full measured content checks.
`tests/test_manuscript_sources.py` plants altered numerical results, erased evidence inventories, reused coverage
sections, changed nested inputs, raster figures and forged publication acceptance. Successful compilation or
word counts do not replace independent content, mathematical and every-page review.

The separate [evidence dataset](https://doi.org/10.5281/zenodo.23875194) retains the grouped study's complete
canonical inputs and raw observations. The original 456-instance and grouped 210-instance studies remain distinct.
Both registered timing criteria failed. Historical publication and software archive versions remain immutable.

## Publication

New manuscript versions require independent acceptance before DOI reservation, followed by final reserved-DOI,
PDF and metadata acceptance before publication. Each manuscript record carries exactly one PDF. Editable sources
and supporting artifacts remain in Git and the separate dataset. The technical report is a report; the research
manuscript is a preprint. Publication does not establish scientific superiority or qualified product acceptance.

The current published versions are [technical report 0.01.003](https://doi.org/10.5281/zenodo.24122924)
and [research preprint 0.03.000](https://doi.org/10.5281/zenodo.24889634).
The paper passed final native-source, metadata, all-51-page, complete single-PDF inventory and anonymous
download verification. Its two preserved timing studies remain negative; this update adds no trials or
superiority claim. The technical report's earlier publication does not establish publication of its working draft.

Historical `publication-gate.json`, `independent-review.json`, `publication-verified.md` and older review records
identify their own dated artifacts. They do not authorize new source or PDF bytes. The current paper mirror is
identified by `publication-v0.03.000.json` and its bound native build receipt; the build receipt retains its original
compilation-phase state, while the publication receipt records the subsequent completed public verification.

[Independent reciprocal dataset verification](independent-public-dataset-relations-review.md) records the links
for the previous manuscript versions and the original dataset file identities.
