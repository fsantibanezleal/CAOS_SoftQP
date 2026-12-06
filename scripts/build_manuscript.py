"""Compile native manuscript sources and refuse unresolved or clipped typesetting."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import importlib.util
import sys

ROOT = Path(__file__).resolve().parents[1]
FROZEN_SOURCE = '2d3f299d80edad49c2599e61bb6e3c875c119043'
ORIGINAL_DIGEST = '3a79bc8abf63f70cac054c26bb5ec19bff0321e0047673d7bc3b239d380f00b5'
ASSET_INPUTS_DIGEST = 'a9d667292dbbe59e381692d106bbbdd23f8f71d4c5960209c048bcadb45766c1'
REPLAY_REFRESH_SOURCE = '4f7bd25161a77cdd1f6a1b970634c9154f939fa0'
REPLAY_REFRESH_DIGEST = 'fb8ac43f6919b80cdb222c42272548ad49a605c9b2d9d302139a9bb120d9eb01'
FROZEN_REPLAY_INDEX_DIGEST = 'c636cfe2adca4208a52de73b54eb0ba953bd8ec98fc3a7372a1913a9d2965da5'
REPLAY_CASE_PATHS = tuple(f'data/derived/softqp/C{number:02d}.json' for number in range(1, 16))
REPLAY_INDEX_PATH = 'data/derived/softqp/index.json'
CASE_TIMINGS = ('elapsed_seconds', 'setup_seconds', 'solve_seconds')
PAPER_FIGURES = {'scalar-objective', 'original-effect', 'cold-times', 'conditioning', 'stream-reuse',
                 'coupled-population', 'coupled-states', 'coupled-formulations', 'directional-lesson'}
REPORT_FIGURES = PAPER_FIGURES | {'architecture', 'formulation-size', 'compatibility', 'control-stream'}
CONTENT_POLICY_FILES = ('check_manuscript_depth.py', 'check_notebook_depth.py', 'check_notebooks.py')

# These are complete, independently reviewed textual repairs to the frozen catalog.
# The original intro is identified by its exact line digest, avoiding redistribution
# of the private locator that this one-line correction removes. No candidate hash
# or projected table can expand the accepted changes.
CATALOG_INTRO_DIGEST = '844ef56bf513b83901604b154f7ce628654c4139a8b38b6a27af5b0bd0b817a1'
CATALOG_INTRO_CORRECTION = 'The scientific contract catalog follows contract-first design (ADR-0080). One row per\n'
CATALOG_REASON_CORRECTIONS = (
    ('Servido por su proveedor declarado; el productor est\u00c3\u0192\u00c2\u00a1 incompleto.',
     'Servido por su proveedor declarado; el productor est\u00e1 incompleto.'),
    ('La API est\u00c3\u0192\u00c2\u00a1 inactiva; el navegador lee artefactos est\u00c3\u0192\u00c2\u00a1ticos.',
     'La API est\u00e1 inactiva; el navegador lee artefactos est\u00e1ticos.'),
    ('El inventario cient\u00c3\u0192\u00c2\u00adfico no ha sido generado.',
     'El inventario cient\u00edfico no ha sido generado.'),
    ('Faltan archivos cient\u00c3\u0192\u00c2\u00adficos declarados.',
     'Faltan archivos cient\u00edficos declarados.'),
)


def frozen_asset_inputs():
    """Read the original complete input map under its unchanged immutable anchor."""
    declared = json.loads((ROOT / 'manuscripts/shared/evidence-inputs.json').read_text(encoding='utf-8'))
    identity = hashlib.sha256(json.dumps(declared['inputs'], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    if identity != ASSET_INPUTS_DIGEST:
        raise ValueError('Frozen evidence input inventory is incomplete or replaced.')
    if declared['frozen_source'] != FROZEN_SOURCE:
        raise ValueError('Frozen evidence input inventory names another source.')
    return declared


def matches_frozen_input(name, canonical, current):
    """After trusted blob-digest verification, admit only two exact catalog texts."""
    original = canonical.replace(b'\r\n', b'\n')
    current = current.replace(b'\r\n', b'\n')
    if name != 'docs/contracts/catalog.md':
        return current == original
    if hashlib.sha256(canonical).hexdigest() != frozen_asset_inputs()['inputs'][name]:
        raise ValueError('Frozen catalog correction authority differs from its original digest.')
    text = original.decode('utf-8')
    lines = text.splitlines(keepends=True)
    if (len(lines) <= 2 or not lines[2].endswith('\n')
            or hashlib.sha256(lines[2][:-1].encode('utf-8')).hexdigest() != CATALOG_INTRO_DIGEST):
        raise ValueError('Frozen catalog introductory correction authority changed.')
    lines[2] = CATALOG_INTRO_CORRECTION
    corrected = ''.join(lines)
    for old, new in CATALOG_REASON_CORRECTIONS:
        if corrected.count(old) != 1:
            raise ValueError('Frozen catalog reason correction authority is absent or duplicated.')
        corrected = corrected.replace(old, new, 1)
    return current in (original, corrected.encode('utf-8'))


def checkout_bytes(name):
    path = (ROOT / name).resolve()
    if not path.is_relative_to(ROOT):
        raise ValueError('Evidence path escapes repository.')
    return path.read_bytes()


def git_bytes(commit, name):
    return subprocess.check_output(['git', 'show', f'{commit}:{name}'], cwd=ROOT)


def archive_identity(blobs):
    digests = {name: hashlib.sha256(value).hexdigest() for name, value in blobs.items()}
    return hashlib.sha256(json.dumps(digests, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def case_without_timing_bytes(raw):
    """Only method-run timing values may change in the reviewed case rebake."""
    case = json.loads(raw)
    for run in case['runs']:
        result = run['result']
        if result is not None:
            for key in CASE_TIMINGS:
                value = result.get(key)
                if value is not None:
                    if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
                        raise ValueError('Replay bake has invalid method timing.')
                    result[key] = 0
    return json.dumps(case, sort_keys=True, separators=(',', ':'))


def verify_replay_cohort(frozen_cases):
    """A current release bake is independent of the frozen report evidence."""
    names = (*REPLAY_CASE_PATHS, REPLAY_INDEX_PATH)
    frozen_index = git_bytes(FROZEN_SOURCE, REPLAY_INDEX_PATH)
    if hashlib.sha256(frozen_index).hexdigest() != FROZEN_REPLAY_INDEX_DIGEST:
        raise ValueError('Frozen replay index differs from its immutable identity.')
    frozen = frozen_cases | {REPLAY_INDEX_PATH: frozen_index}
    current = {name: checkout_bytes(name).replace(b'\r\n', b'\n') for name in names}

    def matches(archived):
        return all(current[name] == archived[name].replace(b'\r\n', b'\n') for name in names)

    if matches(frozen):
        return

    refreshed = {name: git_bytes(REPLAY_REFRESH_SOURCE, name) for name in names}
    if archive_identity(refreshed) != REPLAY_REFRESH_DIGEST:
        raise ValueError('Refreshed replay archive differs from its reviewed identity.')
    if not matches(refreshed):
        raise ValueError('Frozen asset input changed: current replay cases and index do not match either reviewed cohort.')

    index = json.loads(refreshed[REPLAY_INDEX_PATH])['cases']
    expected = [(Path(name).stem, Path(name).name, hashlib.sha256(refreshed[name]).hexdigest())
                for name in REPLAY_CASE_PATHS]
    if [(row['case_id'], row['path'], row['sha256']) for row in index] != expected:
        raise ValueError('Refreshed replay index does not bind the exact cases in order.')
    for name in REPLAY_CASE_PATHS:
        if case_without_timing_bytes(refreshed[name]) != case_without_timing_bytes(frozen[name]):
            raise ValueError(f'Refreshed replay changes non-timing case evidence: {name}')


def admit_frozen_inputs():
    """Verify the complete source inventory and return only immutable Git bytes."""
    declared = frozen_asset_inputs()
    frozen = {}
    for name, digest in declared['inputs'].items():
        canonical = git_bytes(FROZEN_SOURCE, name)
        if hashlib.sha256(canonical).hexdigest() != digest:
            raise ValueError('Frozen asset Git blob changed: ' + name)
        if name not in REPLAY_CASE_PATHS and not matches_frozen_input(name, canonical, checkout_bytes(name)):
            raise ValueError('Frozen asset input changed: ' + name)
        frozen[name] = canonical
    verify_replay_cohort({name: frozen[name] for name in REPLAY_CASE_PATHS})
    return frozen


def require_evidence(source):
    """Bind both scientific populations even when the shared driver is used directly."""
    source = Path(source).resolve()
    if not source.is_relative_to(ROOT / 'manuscripts'):
        return
    path = 'data/derived/experiments/campaign.json'
    raw = git_bytes(FROZEN_SOURCE, path)
    live = checkout_bytes(path)
    if (hashlib.sha256(raw).hexdigest() != ORIGINAL_DIGEST
            or live.replace(b'\r\n', b'\n') != raw.replace(b'\r\n', b'\n')):
        raise ValueError('Original study differs from its immutable numerical authority.')
    campaign = json.loads(raw)
    ep = campaign['primary_endpoint']
    values = {'OriginalEstimate': 100 * ep['median_relative_reduction'],
              'OriginalLower': 100 * ep['confidence_interval_95'][0],
              'OriginalUpper': 100 * ep['confidence_interval_95'][1],
              'OriginalPairs': ep['paired_samples']}
    expected = '% Exact exported original-study summary; no inferential recomputation.\n'
    expected += ''.join('\\newcommand{\\' + name + '}{' +
                        (str(value) if name == 'OriginalPairs' else f'{value:.6f}') + '}\n'
                        for name, value in values.items())
    if (source.parent / 'original-results.tex').read_text(encoding='utf-8') != expected:
        raise ValueError('Original-study result macros differ from immutable evidence.')
    spec = importlib.util.spec_from_file_location('accepted_grouped_evidence', ROOT / 'manuscripts/coupled-peak-study/build.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if (source.parent / 'results.tex').read_text(encoding='utf-8') != module.result_macros():
        raise ValueError('Grouped-study result macros differ from independent evidence.')
    manifest = json.loads((source.parent / 'generated/asset-manifest.json').read_text(encoding='utf-8'))
    declared = frozen_asset_inputs()
    if manifest['source_commit'] != FROZEN_SOURCE or declared['frozen_source'] != FROZEN_SOURCE or manifest['source_inputs'] != declared['inputs']:
        raise ValueError('Asset evidence identity differs from its frozen source.')
    admit_frozen_inputs()
    expected_figures = {'figures/' + name + '.pdf' for name in (PAPER_FIGURES if source.parent.name == 'coupled-peak-study' else REPORT_FIGURES)}
    if {f['file'] for f in manifest['figures']} != expected_figures or len(manifest['figures']) != len(expected_figures):
        raise ValueError('Derived vector figure inventory is incomplete or replaced.')
    for figure in manifest['figures']:
        path = (source.parent / figure['file']).resolve()
        if not path.is_relative_to(source.parent) or hashlib.sha256(path.read_bytes()).hexdigest() != figure['sha256']:
            raise ValueError('Derived vector figure differs from asset manifest.')


def load_module(name, path):
    """Load policy code from the same checkout as the source and restore prior imports."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    previous = sys.modules.get(name)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        if previous is None:
            del sys.modules[name]
        else:
            sys.modules[name] = previous
    return module


def learning_projection(source):
    return load_module('softqp_learning_projection', source.parent / 'generate_learning_fields.py')


def paired_study_diagnostics(source):
    return load_module('softqp_study_diagnostics', source.parent / 'generate_study_diagnostics.py')


def content_guard():
    """Bind the canonical guard to its exact parser in this checkout."""
    folder = ROOT / 'scripts'
    parser = load_module('check_notebook_depth', folder / 'check_notebook_depth.py')
    previous = sys.modules.get('check_notebook_depth')
    sys.modules['check_notebook_depth'] = parser
    try:
        return load_module('softqp_manuscript_depth', folder / 'check_manuscript_depth.py')
    finally:
        if previous is None:
            del sys.modules['check_notebook_depth']
        else:
            sys.modules['check_notebook_depth'] = previous


def policy_inventory(source):
    """Hash policy text with Git's LF normalization for cross-checkout identity."""
    source = Path(source).resolve()
    if not source.is_relative_to(ROOT / 'manuscripts'):
        return {}
    paths = [* (ROOT / 'manuscripts/shared').glob('*.py'),
             * (ROOT / 'manuscripts/shared').glob('*.json'),
             ROOT / 'manuscripts/shared/requirements.txt', ROOT / 'docs/design/SDD.md',
             ROOT / 'docs/contracts/catalog.md', ROOT / 'manuscripts/coupled-peak-study/build.py',
             ROOT / 'product.json', *(ROOT / 'scripts' / name for name in CONTENT_POLICY_FILES)]
    if source.parent.name == 'soft-constraint-study':
        projection = learning_projection(source)
        paths.extend([Path(projection.__file__), projection.CATALOG])
        paths.extend(path for path, _ in projection.schema_catalog().values())
    if source.parent.name == 'coupled-peak-study':
        diagnostics = paired_study_diagnostics(source)
        paths.extend([Path(diagnostics.__file__), diagnostics.TARGET / 'manifest.json',
                      diagnostics.ORIGINAL / 'trials.jsonl'])
    return {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes().replace(b'\r\n', b'\n')).hexdigest() for p in sorted(paths)}


def source_inventory(source):
    """Resolve document-root paths as pdflatex does, including nested inputs."""
    source = Path(source).resolve()
    root = source.parent
    files, pending = {}, [source]
    pending += [p for p in [root / 'coverage.json', root / 'generated/asset-manifest.json'] if p.is_file()]
    while pending:
        path = pending.pop()
        if not path.is_relative_to(root):
            raise ValueError("Manuscript input escapes its source directory.")
        if not path.is_file():
            raise ValueError(f"Missing manuscript input: {path.name}")
        relative = path.relative_to(root).as_posix()
        if relative in files:
            continue
        files[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        if path.suffix != '.tex':
            continue
        text = re.sub(r'(?<!\\)%.*', '', path.read_text(encoding='utf-8'))
        for match in re.finditer(r'\\(input|include|includegraphics|bibliography)(?:\[[^]]*\])?\{([^}]+)\}', text):
            command, raw = match.groups()
            for name in raw.split(',') if command == 'bibliography' else [raw]:
                if '\\' in name:
                    raise ValueError('Dynamic manuscript file paths are not admitted.')
                target = root / name
                if not target.suffix:
                    target = target.with_suffix('.bib' if command == 'bibliography' else '.pdf' if command == 'includegraphics' else '.tex')
                pending.append(target.resolve())
    return files


def require_content(source):
    source = Path(source).resolve()
    if not source.is_relative_to(ROOT / 'manuscripts'):
        return
    module = content_guard()
    findings = module.check(ROOT, only=source.parent.name)
    cov = json.loads((source.parent / 'coverage.json').read_text(encoding='utf-8'))
    doc = module.load(source.parent)
    for group in ['methods', 'contracts', 'claims']:
        regions = []
        for label in cov.get(group, {}).values():
            _, holder = module.region_of(doc, label)
            if holder is not None:
                regions.append((holder.start, holder.end))
        if len(set(regions)) != len(regions):
            findings.append(f'{group}: distinct requirements alias the same content region')
    text = '\n'.join((source.parent / p).read_text(encoding='utf-8') for p in source_inventory(source) if p.endswith('.tex'))
    if re.search(r'\\chapter\b|\[chapter\]', text):
        findings.append('The base-derived section-based documents cannot contain chapter structure.')
    expected = 'Preprint' if cov['kind'] == 'manuscript' else 'Technical report'
    if f'\\newcommand{{\\doctype}}{{{expected}}}' not in source.read_text(encoding='utf-8'):
        findings.append('Document-type identity does not match coverage kind.')
    if findings:
        raise ValueError('Manuscript content/coverage refused:\n' + '\n'.join(findings))
    if source.parent.name == 'soft-constraint-study':
        learning_projection(source).verify_projection()
    if source.parent.name == 'coupled-peak-study':
        diagnostics = paired_study_diagnostics(source)
        diagnostics.verify_rendered()
        diagnostics.verify_study_depth(module, doc, cov, source_inventory(source))


def compile_document(source, output, *, compiler=None, runner=subprocess.run):
    source, output = Path(source).resolve(), Path(output).resolve()
    text = source.read_text(encoding="utf-8")
    if not re.search(r"\\documentclass(?:\[[^]]*\])?\{(?:article|report|IEEEtran|elsarticle|revtex4-2)\}", text):
        raise ValueError("A manuscript requires an admitted native LaTeX document class.")
    compiler = compiler or shutil.which("pdflatex")
    if compiler is None:
        raise RuntimeError("Install a LaTeX distribution providing pdflatex.")
    output.mkdir(parents=True, exist_ok=False)
    command = [str(compiler), "-interaction=nonstopmode", "-halt-on-error",
               "-file-line-error", "-restrict-write18" if os.name == "nt" else "-shell-restricted", "-recorder",
               f"-output-directory={output}", source.name]
    for index in range(6):
        result = runner(command, cwd=source.parent, capture_output=True, timeout=120)
        (output / f"pass-{index + 1}.stdout.log").write_bytes(result.stdout + result.stderr)
        if result.returncode:
            raise RuntimeError(f"LaTeX compilation failed on pass {index + 1}; inspect its log.")
        if index == 0 and re.search(r'\\bibliography\{', text):
            bibtex = shutil.which('bibtex')
            if bibtex is None:
                raise RuntimeError('Install BibTeX for the cited bibliography.')
            env = dict(os.environ)
            env['BIBINPUTS'] = str(source.parent) + os.pathsep + env.get('BIBINPUTS', '')
            bibliography = runner([bibtex, source.stem], cwd=output, env=env,
                                  capture_output=True, timeout=120)
            (output / 'bibtex.stdout.log').write_bytes(bibliography.stdout + bibliography.stderr)
            if bibliography.returncode:
                raise RuntimeError('BibTeX compilation failed; inspect its external log.')
        if index >= 2:
            current_log = (output / f'{source.stem}.log').read_text(encoding='utf-8', errors='replace')
            if 'Label(s) may have changed' not in current_log:
                break
    log = (output / f"{source.stem}.log").read_text(encoding="utf-8", errors="replace")
    problems = re.findall(
        r"^.*(?:Overfull \\[hv]box|Underfull \\[hv]box|undefined references|"
        r"(?:Citation|Reference) .+ undefined|multiply-defined labels|"
        r"LaTeX(?: Font)? Warning:|Package .+ Warning:|Missing character:).*$", log, re.MULTILINE)
    if problems:
        raise RuntimeError("Unresolved or clipped LaTeX output:\n" + "\n".join(problems))
    pdf = output / f"{source.stem}.pdf"
    if not pdf.is_file() or not pdf.read_bytes().startswith(b"%PDF-"):
        raise RuntimeError("The compiler did not produce a PDF.")
    return pdf


def build(source, output=None):
    source = Path(source).resolve()
    if output is None:
        scratch = os.environ.get("CAOS_TEMP_ROOT")
        if not scratch:
            raise ValueError("Set an external CAOS_TEMP_ROOT or supply --output explicitly.")
        scratch = Path(scratch).resolve()
        root = Path(__file__).resolve().parents[1]
        if scratch.is_relative_to(root):
            raise ValueError("CAOS_TEMP_ROOT must be outside the repository.")
        scratch.mkdir(parents=True, exist_ok=True)
        # Only allocate the name here; the compiler creates the actual fresh folder.
        output = Path(tempfile.mkdtemp(prefix="softqp-manuscript-", dir=scratch))
        output.rmdir()
    require_content(source)
    require_evidence(source)
    inputs = source_inventory(source)
    policies = policy_inventory(source)
    driver = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    pdf = compile_document(source, output)
    if source_inventory(source) != inputs or policy_inventory(source) != policies or hashlib.sha256(Path(__file__).read_bytes()).hexdigest() != driver:
        raise RuntimeError("Manuscript source, figure or compiler driver changed during compilation.")
    require_evidence(source)
    receipt = {"state": "compiled-awaiting-independent-page-review", "engine": "pdflatex",
               "source_sha256": inputs[source.name], "inputs_sha256": inputs,
               "compiler_driver_sha256": driver,
               "policy_inputs_sha256": policies,
               "policy_text_newlines": "LF-normalized, matching committed Git text",
               "bytes": pdf.stat().st_size, "sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
               "warnings": 0, "overfull": 0, "underfull": 0}
    pdf.with_suffix(".build.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    return pdf


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    print(build(args.source, args.output))


if __name__ == "__main__":
    main()
