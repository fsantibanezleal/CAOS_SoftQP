# Independent adversarial review: SoftQP technical report working draft

- Review date: 2026-12-12
- Reviewed source commit: `5cc496cb06dcb65fd53c2895d8d89d8bc0ffac10`
- Reviewed PDF: `main.pdf`
- PDF SHA-256: `4036168f385ec9c4d10a88a4ae5c244fc3f818834e66857b93afe7ff9bfd60ca`
- PDF size: 1,422,482 bytes; 266 letter-size pages
- Build-receipt state: `compiled-awaiting-independent-page-review` (preserved as the original compiler-phase state)

## Verdict

**ACCEPT as a separately versioned working artifact.** All 266 rendered pages were inspected. No blank or duplicate pages, clipping, overlaps, broken equations, or broken figures were found. Running headers and repeated table headers are present and do not overlap. The PDF uses embedded fonts; the build receipt reports zero warnings, overfull boxes, and underfull boxes.

The bibliography correctly identifies PIQP as the 2023 IEEE Conference on Decision and Control paper, pages 1088–1093, and graph warm-starting as the 2026 Learning for Dynamics and Control Conference paper in PMLR 331, pages 662–677. Both entries are legible in the rendered references.

The report is an article using the shared CAOS Research LaTeX base, sections, and the explicit “Technical report / Working draft” identity. It is separate from the research manuscript. Numerical results and limitations match the reviewed evidence; the added software checks do not claim performance or generalization. The older published seven-method PDF remains a distinct immutable record.

## Bounded finding and release status

Table 20 appears on page 21 between a sentence split across pages 20 and 22. LaTeX centers it on a float page, leaving substantial whitespace. This is awkward flow, not clipping or loss of text.

This acceptance covers only the working-draft artifact. It is not acceptance for DOI reservation, Zenodo upload, scientific qualification, or whole-product release. The revised report is not publication-ready until the product's scientific and publication gates pass.
