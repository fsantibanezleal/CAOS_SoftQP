"""Derive method-specific diagnostics from the exact completed experiments."""

import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import re
from statistics import median
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TARGET = HERE / "study-diagnostics"
ORIGINAL = ROOT / "data" / "derived" / "experiments"
SUMMARY = HERE / "results" / "summary" / "summary.json"
TRIALS_SHA256 = "67c3d72a7b62d414d0a0f1b61fc18b5450b6a43c191ab6b7f78ac2c96fe39e39"
CAMPAIGN_SHA256 = "3a79bc8abf63f70cac054c26bb5ec19bff0321e0047673d7bc3b239d380f00b5"
SUMMARY_SHA256 = "c82bf30bb53c7c10d464fc446bd2b99ee774b581dbe3f4dced86194e1fe54c6d"
ARCHIVE_SHA256 = "45b4eceda69f80a30a4ce349d0e9baefacace0de394fe315f3c392260ea8d418"
OUTPUT_MANIFEST_SHA256 = "605b512609f2d6bf07ae5f48552ccbbbf20eedd6257cbd591bc98c21f1c4e273"
SPLITS = ("development", "heldout", "robustness")
FAMILIES = ("sparse", "thermal")
ORIGINAL_METHODS = ("asymmetric", "lifted", "daqp")
ORIGINAL_LABELS = ("Side-specific", "Lifted OSQP", "DAQP")
GROUP_METHODS = ("native", "epigraph-default", "epigraph-fixed", "row-split-default",
                 "row-split-fixed", "daqp-direct", "daqp-lp-model",
                 "daqp-prox-auto", "daqp-prox-forced")
GROUP_LABELS = ("Native", "Epigraph", "Epigraph fixed", "Row split", "Row split fixed",
                "DAQP direct", "DAQP linear", "DAQP auto", "DAQP forced")
STATES = ("accepted", "accuracy-rejected", "incompatible", "oracle-failed", "timeout")
STATE_LABELS = ("Accepted", "Rejected", "Incompatible", "Oracle failed", "Timeout")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest_file(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def read_json(path, digest):
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == digest, f"Unexpected input bytes: {path.name}")
    return json.loads(raw)


def eligible_seconds(value):
    return type(value) in (float, int) and math.isfinite(value) and value > 0


def separable_observations():
    original = read_json(ORIGINAL / "campaign.json", CAMPAIGN_SHA256)
    path = ORIGINAL / "trials.jsonl"
    require(digest_file(path) == TRIALS_SHA256, "Original trial journal changed.")
    eligibility = original["protocol"]["primary_endpoint"]
    groups = defaultdict(dict)
    counts = Counter()
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            row = json.loads(line)
            if row["warmup"]:
                continue
            counts[(row["split"], row["state"])] += 1
            if (row["split"] == "heldout" and row["family"] == eligibility["family"]
                    and row["n"] >= eligibility["n_minimum"] and row["density"] == eligibility["density"]
                    and row["method"] in ORIGINAL_METHODS):
                group = groups[(row["id"], row["repetition"])]
                require(row["method"] not in group, "Duplicate method in an original paired observation.")
                group[row["method"]] = row
    records = []
    for _, group in sorted(groups.items()):
        require(set(group) == set(ORIGINAL_METHODS), "Original paired observation has missing methods.")
        require(all(row["state"] == "accepted" and eligible_seconds(row["elapsed_seconds"])
                    for row in group.values()), "Original pair is unaccepted or untimed.")
        native = group["asymmetric"]
        baseline = min(("lifted", "daqp"), key=lambda method: group[method]["elapsed_seconds"])
        cost = {}
        for method, row in group.items():
            setup, solve = row["native_setup_seconds"], row["native_solve_seconds"]
            require(all(type(value) in (int, float) and math.isfinite(value) and value >= 0
                        for value in (setup, solve)), "Missing or invalid native timing component.")
            cost[method] = (row["elapsed_seconds"], setup, solve)
        records.append({"seed": native["seed"], "n": native["n"], "baseline": baseline,
                        "reduction": 1 - cost["asymmetric"][0] / cost[baseline][0], "cost": cost})
    primary = original["primary_endpoint"]
    require(len(records) == primary["paired_samples"] == 168 and len({key[0] for key in groups}) == 24,
            "The original primary population does not reconcile.")
    require(math.isclose(median(row["reduction"] for row in records),
                         primary["median_relative_reduction"], rel_tol=0, abs_tol=1e-15),
            "The paired original reduction does not match the registered estimate.")
    require(sum(counts.values()) == 19152, "Original measured counts do not reconcile.")
    return records, counts


def grouped_observations(path):
    require(digest_file(path) == ARCHIVE_SHA256, "Directional evidence archive changed.")
    summary = read_json(SUMMARY, SUMMARY_SHA256)
    cases, methods, recorded = {}, Counter(), Counter()
    unique = set()
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read("MANIFEST.json"))
        require(manifest["protocol_sha256"] == summary["protocol_sha256"]
                and manifest["source_commit"] == summary["source_commit"]
                and manifest["final_review_sha256"] == summary["evidence_review_sha256"],
                "Archive identity differs from the checked summary.")
        for split in SPLITS:
            member = f"{split}/trials.csv"
            raw = archive.read(member)
            expected = manifest["members"][member]
            require(len(raw) == expected["bytes"] and hashlib.sha256(raw).hexdigest() == expected["sha256"],
                    f"Archive member differs: {member}")
            for row in csv.DictReader(io.StringIO(raw.decode("utf-8"))):
                identity = (split, row["id"], row["method"], row["repetition"])
                require(identity not in unique and row["split"] == split and row["family"] in FAMILIES
                        and row["method"] in GROUP_METHODS, "Unknown or duplicate grouped trial key.")
                unique.add(identity)
                key = (split, row["id"])
                original = (row["family"], int(row["seed"]))
                require(cases.setdefault(key, original) == original, "Inconsistent archive case identity.")
                if row["warmup"] == "False":
                    methods[(split, row["method"], row["state"])] += 1
                    recorded[(split, row["state"])] += 1
    require(len(cases) == 210 and len(unique) == 7560 and sum(recorded.values()) == 5670,
            "The grouped observed population does not reconcile.")
    require(all(recorded[(split, state)] == summary["counts"][split].get(state, 0)
                for split in SPLITS for state in STATES), "Grouped observation states differ from the summary.")
    primary = summary["primary"]
    pairs = []
    keys = {slot for split, slot in cases if split == "heldout"}
    require(len(keys) == primary["denominator"] == len(primary["pairs"]) == 144
            and keys == {row["id"] for row in primary["pairs"]}, "Grouped primary keys do not reconcile.")
    for row in primary["pairs"]:
        family, seed = cases["heldout", row["id"]]
        require(seed == row["seed"], "Grouped primary seed does not match archive.")
        pairs.append(dict(row, family=family))
    require(sum(bool(row["failure_reasons"]) for row in pairs) == primary["failed_pairs"] == 9,
            "Grouped primary failure count does not reconcile.")
    return pairs, methods


def table(metric, caption, columns, rows):
    width = "@{}X" + "r" * (len(columns) - 1) + "@{}"
    parts = [r"\begin{table}[htbp]\centering\small", rf"\caption{{{caption}}}\label{{tab:{metric}}}",
             rf"\begin{{tabularx}}{{\textwidth}}{{{width}}}\toprule",
             " & ".join(columns) + r"\\\midrule"]
    parts.extend(" & ".join(str(cell) for cell in row) + r"\\" for row in rows)
    parts.extend([r"\bottomrule", r"\end{tabularx}", r"\end{table}"])
    (TARGET / f"{metric}.tex").write_text("\n".join(parts) + "\n", encoding="utf-8", newline="\n")


def paper_figure(name, caption, fig, plt):
    fig.tight_layout()
    fig.savefig(TARGET / f"{name}.pdf", metadata={"Title": caption,
                "Author": "Felipe Santibanez-Leal", "CreationDate": None, "ModDate": None})
    plt.close(fig)
    tex = (r"\begin{figure}[htbp]\centering" + "\n"
           + rf"\includegraphics[width=.88\textwidth]{{study-diagnostics/{name}.pdf}}" + "\n"
           + rf"\caption{{{caption}}}\label{{fig:{name}}}" + "\n"
           + r"\end{figure}" + "\n")
    (TARGET / f"{name}.tex").write_text(tex, encoding="utf-8", newline="\n")


def separable_assets(records, counts, plt):
    seeds = sorted({row["seed"] for row in records})
    seeds_data = {seed: [row for row in records if row["seed"] == seed] for seed in seeds}
    count_rows = [(split.title(), counts[(split, "accepted")], counts[(split, "incompatible")],
                   sum(count for (role, _), count in counts.items() if role == split))
                  for split in SPLITS]
    table("separable-dispositions",
          "Measured outcomes of the original separable experiment by split, retaining every incompatible cell in the complete observed count.",
          ("Split", "Accepted", "Incompatible", "Measured"), count_rows)
    table("separable-seeds",
          "Observed source-seed membership and paired timing summaries for the original primary population, without a new inferential interval.",
          ("Seed", "Pairs", "Lift fastest", "DAQP fastest", "Median reduction (\\%)"),
          [(seed, len(rows), sum(row["baseline"] == "lifted" for row in rows),
            sum(row["baseline"] == "daqp" for row in rows),
            f'{100 * median(row["reduction"] for row in rows):.2f}') for seed, rows in seeds_data.items()])
    parts = [[(1000 * row["cost"][method][j]) for row in records]
             for method in ORIGINAL_METHODS for j in range(3)]
    table("separable-clocks",
          "Marginal timing component medians on identical original primary instance and repetition keys, with units of milliseconds throughout.",
          ("Method", "Complete call", "Native setup", "Native solve"),
          [(label, *(f"{median(values):.4f}" for values in parts[3*i:3*i+3]))
           for i, label in enumerate(ORIGINAL_LABELS)])
    table("separable-dimensions",
          "Descriptive original relative end-to-end effects by decision dimension and selected faster reference, keeping every primary observation.",
          ("Original dimension", "Pairs", "Lift fastest", "DAQP fastest", "Median reduction (\\%)"),
          [(n, len(rows), sum(row["baseline"] == "lifted" for row in rows),
            sum(row["baseline"] == "daqp" for row in rows),
            f'{100 * median(row["reduction"] for row in rows):.2f}')
           for n in sorted({row["n"] for row in records}) for rows in [[r for r in records if r["n"] == n]]])

    fig, ax = plt.subplots(figsize=(6.3, 3.15))
    for i, (seed, rows) in enumerate(seeds_data.items()):
        values = [100 * row["reduction"] for row in rows]
        ax.scatter([i] * len(values), values, s=12, color=".55")
        ax.scatter([i], [median(values)], marker="D", s=26, color="black")
    ax.axhline(0, color=".55", linestyle=":")
    ax.axhline(10, color=".25", linestyle="--")
    ax.set(xticks=range(len(seeds)), xticklabels=seeds, xlabel="Generator seed cluster",
           ylabel="Paired complete-call reduction (%)")
    paper_figure("separable-seed-effects",
                 "Every original paired timing reduction by generator seed, with descriptive medians in diamonds and the ten-percent criterion dashed.",
                 fig, plt)

    fig, axes = plt.subplots(1, 3, figsize=(7.3, 2.7))
    for j, (axis, title) in enumerate(zip(axes, ("Complete call", "Native setup", "Native solve"), strict=True)):
        axis.boxplot([parts[j], parts[j+3], parts[j+6]], tick_labels=("Side", "Lift", "DAQP"),
                     flierprops={"markersize": 2, "marker": "o"})
        axis.set(title=title, ylabel="Duration (ms)" if j == 0 else "")
    paper_figure("separable-cost-parts",
                 "Observed complete-call and native component durations on shared original primary keys, displayed separately because their clock coverage differs.",
                 fig, plt)


def grouped_assets(pairs, methods, plt):
    populations = {family: [row for row in pairs if row["family"] == family] for family in FAMILIES}
    winners = {family: Counter(row["fastest_baseline"] for row in rows) for family, rows in populations.items()}
    table("directional-family", "Family-level descriptions of the full grouped held-out population with prescribed scores retained for all failed pairs.",
          ("Family", "Population", "Failed pairs", "Median score (\\%)"),
          [(family.title(), len(rows), sum(bool(row["failure_reasons"]) for row in rows),
            f'{100 * median(row["reduction"] for row in rows):.2f}') for family, rows in populations.items()])
    occurring = [m for m in GROUP_METHODS if any(winners[f][m] for f in FAMILIES)]
    table("directional-baselines", "Selected compatible baseline counts by family under the locked fastest-median rule, including inputs with no selected baseline.",
          ("Selected baseline", "Sparse", "Thermal"),
          [(GROUP_LABELS[GROUP_METHODS.index(m)], *(winners[f][m] for f in FAMILIES)) for m in occurring]
          + [("No selected baseline", *(winners[f][None] for f in FAMILIES))])
    table("directional-method-states", "Measured held-out grouped observations by policy and recorded state, including all incompatible, unavailable, rejected and timed-out observations.",
          ("Policy", *STATE_LABELS),
          [(label, *(methods[("heldout", method, state)] for state in STATES))
           for method, label in zip(GROUP_METHODS, GROUP_LABELS, strict=True)])
    contrasts = (("Default versus fixed epigraph", "epigraph-default", "epigraph-fixed"),
                 ("Default versus fixed row split", "row-split-default", "row-split-fixed"),
                 ("Automatic versus forced proximal DAQP", "daqp-prox-auto", "daqp-prox-forced"))
    same_input = []
    for label, first, second in contrasts:
        values = [row["median_seconds"] for row in pairs if first in row["median_seconds"]
                  and second in row["median_seconds"]]
        effect = median(100 * (1 - v[second] / v[first]) for v in values)
        same_input.append((label, len(values), f"{effect:.2f}"))
    table("directional-policies", "Descriptive matched within-family-of-solver policy contrasts on held-out inputs with accepted medians for both fixed configurations.",
          ("First versus second policy", "Pairs", "Median reduction (\\%)"), same_input)

    fig, ax = plt.subplots(figsize=(5.8, 3))
    for i, (family, rows) in enumerate(populations.items()):
        for failed, marker in ((False, "o"), (True, "x")):
            values = [100 * row["reduction"] for row in rows if bool(row["failure_reasons"]) == failed]
            ax.scatter([i + (.13 if failed else 0)] * len(values), values, marker=marker,
                       color=".36" if failed else ".62", s=15)
        ax.scatter([i-.13], [100 * median(row["reduction"] for row in rows)], marker="D", color="black", s=30)
    ax.axhline(0, color=".5", linestyle=":")
    ax.set(xticks=range(len(FAMILIES)), xticklabels=[f.title() for f in FAMILIES],
           ylabel="Paired score (%)", xlabel="Original model family")
    paper_figure("directional-family-effects",
                 "All grouped held-out pair scores split by original model family, with diamonds for descriptive medians and crosses marking failed pairs.",
                 fig, plt)

    fig, ax = plt.subplots(figsize=(6.4, 3.05))
    labels = [GROUP_LABELS[GROUP_METHODS.index(m)] for m in occurring] + ["None"]
    for i, family in enumerate(FAMILIES):
        ax.barh([j + i * .33 for j in range(len(labels))],
                [winners[family][m] for m in occurring] + [winners[family][None]],
                height=.32, color=(".35", ".73")[i], label=family.title())
    ax.set(yticks=[j + .165 for j in range(len(labels))], yticklabels=labels,
           xlabel="Held-out inputs selecting reference (count)")
    ax.legend()
    paper_figure("directional-reference-choice",
                 "Observed choices of fastest compatible reference on grouped held-out inputs, including the no-reference disposition and separated original model families.",
                 fig, plt)
    return same_input


def result_macros(records, pairs, contrasts):
    seed_reductions = defaultdict(list)
    dimension_reductions = defaultdict(list)
    family_reductions = defaultdict(list)
    family_failures = Counter()
    automatic = Counter()
    for row in records:
        seed_reductions[row["seed"]].append(row["reduction"])
        dimension_reductions[row["n"]].append(row["reduction"])
    for row in pairs:
        family_reductions[row["family"]].append(row["reduction"])
        family_failures[row["family"]] += bool(row["failure_reasons"])
        automatic[row["family"]] += row["fastest_baseline"] == "daqp-prox-auto"
    seeds = sorted((median(values), seed) for seed, values in seed_reductions.items())
    first, last = seeds[0], seeds[-1]
    values = {
        "SeparableDAQPCount": sum(row["baseline"] == "daqp" for row in records),
        "SeparableLowSeed": first[1], "SeparableLowMedian": f"{100 * first[0]:.2f}",
        "SeparableHighSeed": last[1], "SeparableHighMedian": f"{100 * last[0]:.2f}",
        "SeparableSmallMedian": f"{100 * median(dimension_reductions[128]):.2f}",
        "SeparableLargeMedian": f"{100 * median(dimension_reductions[256]):.2f}",
        "SeparableNativeTime": f'{1000 * median(row["cost"]["asymmetric"][0] for row in records):.2f}',
        "SeparableDAQPTime": f'{1000 * median(row["cost"]["daqp"][0] for row in records):.2f}',
        "DirectionalSelected": sum(row["fastest_baseline"] is not None for row in pairs),
        "DirectionalAuto": sum(automatic.values()),
    }
    for family in FAMILIES:
        name = family.capitalize()
        values[f"Directional{name}Count"] = len(family_reductions[family])
        values[f"Directional{name}Failures"] = family_failures[family]
        values[f"Directional{name}Median"] = f"{100 * median(family_reductions[family]):.2f}"
        values[f"Directional{name}Auto"] = automatic[family]
    for name, (_, count, effect) in zip(("Epigraph", "RowSplit", "Proximal"), contrasts, strict=True):
        values[f"Directional{name}Pairs"] = count
        values[f"Directional{name}Effect"] = effect
    (TARGET / "descriptive-values.tex").write_text(
        "% Descriptive scientific values generated from the immutable archives.\n"
        + "".join(rf"\newcommand{{\{name}}}{{{value}}}" + "\n" for name, value in values.items()),
        encoding="utf-8", newline="\n",
    )


def verify_rendered():
    manifest_path = TARGET / "manifest.json"
    require(digest_file(manifest_path) == OUTPUT_MANIFEST_SHA256, "Method diagnostics manifest differs.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    require(manifest["sources"] == {"original-trials": TRIALS_SHA256, "original-summary": CAMPAIGN_SHA256,
                                   "grouped-archive": ARCHIVE_SHA256, "grouped-summary": SUMMARY_SHA256},
            "Method diagnostics source identities differ.")
    require(digest_file(ORIGINAL / "trials.jsonl") == TRIALS_SHA256, "Original trial journal changed.")
    outputs = {path.name: digest_file(path) for path in TARGET.iterdir()
               if path.suffix in {".tex", ".pdf"}}
    require(len(outputs) == 17 and outputs == manifest["outputs"], "Method diagnostics output set differs.")


def verify_study_depth(depth, document, coverage, source_names):
    """Check method-attributed depth independently of the full paper totals."""
    support = coverage.get("study_support", {})
    expected_sources = {
        "04-separable.tex": "14-separable-study.tex",
        "05-directional.tex": "15-directional-study.tex",
    }
    require(set(support) == set(coverage.get("claims", {})) and len(support) == len(expected_sources),
            "Research draft must account for each proposed method and its experiments.")
    common = ("02-related.tex", "03-problem.tex")
    available_floats = depth.float_labels(document.body)
    claimed = set()
    measures = {}
    for method_name, study_name in expected_sources.items():
        matches = [(claim_id, item) for claim_id, item in support.items()
                   if (item.get("method"), item.get("study")) == (method_name, study_name)]
        require(len(matches) == 1, f"Unexpected study source mapping: {method_name}.")
        claim_id, item = matches[0]
        files = (*common, method_name, study_name)
        require(set(files) <= set(source_names), f"Study source is absent from the article: {method_name}.")
        prose = "\n".join(depth.strip_comments((HERE / name).read_text(encoding="utf-8")) for name in files)
        cited = {key.strip() for group in re.findall(r"\\cite[a-z]*\{([^}]+)\}", prose)
                 for key in group.split(",") if key.strip()}
        totals = {"words": depth.words(prose), "equations": len(depth.DISPLAY.findall(prose)),
                  "references": len(cited), "algorithms": prose.count(r"\begin{algorithm}")}
        for group, prefix, kinds in (("figures", "fig:", {"figure"}),
                                     ("tables", "tab:", {"table", "longtable"})):
            labels = item[group]
            require(len(labels) == len(set(labels)) and all(label.startswith(prefix)
                    and available_floats.get(label) in kinds and label not in claimed for label in labels),
                    f"Invalid or shared {group} in the study mapping for {claim_id} ({method_name}).")
            claimed.update(labels)
            totals[group] = len(labels)
        for metric, floor in depth.FLOORS["manuscript"].items():
            require(totals[metric] >= floor,
                    f"Study {claim_id} requires {floor} {metric}, covering {totals[metric]}.")
        measures[claim_id] = totals
    return measures


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--grouped-archive", type=Path, help="Exact published archive, required for regeneration.")
    args = parser.parse_args()
    if args.grouped_archive is None:
        verify_rendered()
        return
    records, counts = separable_observations()
    pairs, methods = grouped_observations(args.grouped_archive)
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({"font.size": 9, "axes.spines.top": False, "axes.spines.right": False,
                         "pdf.fonttype": 42})
    TARGET.mkdir(exist_ok=True)
    separable_assets(records, counts, plt)
    contrasts = grouped_assets(pairs, methods, plt)
    result_macros(records, pairs, contrasts)
    manifest = {"sources": {"original-trials": TRIALS_SHA256, "original-summary": CAMPAIGN_SHA256,
                            "grouped-archive": ARCHIVE_SHA256, "grouped-summary": SUMMARY_SHA256},
                "outputs": {path.name: digest_file(path) for path in sorted(TARGET.iterdir())
                            if path.suffix in {".pdf", ".tex"}}}
    (TARGET / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    verify_rendered()
    print(f"{len(records)} original pairs, {len(pairs)} grouped pairs, {len(manifest['outputs'])} outputs.")


if __name__ == "__main__":
    main()
