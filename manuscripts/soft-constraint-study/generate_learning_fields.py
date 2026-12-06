"""Project the learning catalog's wire schemas into the report's field appendix."""

import argparse
import hashlib
import json
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
CONTRACTS = HERE.parents[1] / "docs" / "contracts"
CATALOG = CONTRACTS / "learning-catalog.md"
TARGET = HERE / "generated" / "learning-wire-fields.tex"
COVERAGE = HERE / "coverage.json"

SCHEMA_LINK = re.compile(r"(?:docs/contracts/)?schemas/(softqp-[a-z0-9-]+\.schema\.json)")


def schema_catalog():
    """Use the catalog rows themselves to determine schema identity and wire version."""
    catalog = CATALOG.read_text(encoding="utf-8")
    descriptions, _, inventory = catalog.partition("\n## Contract inventory\n")
    schemas = {}
    for line in descriptions.splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.replace(chr(96), "").strip() for cell in line.strip("|").split("|")]
        match = SCHEMA_LINK.search(line)
        if match is None:
            continue
        version = cells[1]
        if re.fullmatch(r"\d+\.\d+\.\d+|softqp\.[a-z0-9.-]+/\d+(?:\s*,.*)?", version) is None:
            raise ValueError(f"Catalog row {cells[0]} has an invalid wire version: {version}")
        filename = match[1]
        slug = filename.removeprefix("softqp-").removesuffix(".schema.json")
        if slug in schemas:
            raise ValueError(f"Duplicate catalog schema {filename}")
        schemas[slug] = CONTRACTS / "schemas" / filename, version
    if not schemas:
        raise ValueError("No learning schemas were found in the catalog.")
    if inventory:
        verify_inventory_index(inventory, schemas)
    return schemas


def verify_inventory_index(inventory, schemas):
    """Check the supplemental semver index without replacing exact wire discriminators."""
    indexed = {}
    for line in inventory.splitlines():
        match = SCHEMA_LINK.search(line)
        if not line.startswith("|") or match is None:
            continue
        slug, version, *_ = [cell.replace(chr(96), "").strip() for cell in line.strip("|").split("|")]
        if slug in indexed:
            raise ValueError(f"Duplicate supplemental contract inventory ID {slug}")
        indexed[slug] = match[1], version
    expected = {}
    for slug, (path, version) in schemas.items():
        if version.startswith("softqp."):
            wire, _, explicit_version = version.partition(", schema ")
            version = explicit_version or f"{wire.rsplit('/', 1)[1]}.0.0"
        expected[slug] = path.name, version
    if indexed != expected:
        raise ValueError("The supplemental contract inventory differs from the authoritative schema rows.")


def literal(value):
    """Typeset exact identifiers and restrictions with the report's xurl line breaking."""
    if value == "":
        return r"\texttt{empty}"
    for delimiter in "|!+@~;":
        if delimiter not in value:
            return rf"\path{delimiter}{value}{delimiter}"
    raise ValueError(f"No safe LaTeX delimiter for {value!r}")


DICTIONARIES = {"properties", "patternProperties", "$defs", "dependentSchemas"}
ALTERNATIVES = {"allOf", "anyOf", "oneOf", "prefixItems"}
SINGLE = {"items", "contains", "not", "if", "then", "else", "additionalProperties",
          "propertyNames", "unevaluatedProperties", "unevaluatedItems"}
ANNOTATIONS = {"$schema", "$id", "default", "examples", "title", "description",
               "$comment", "type", "required", *DICTIONARIES, *ALTERNATIVES, *SINGLE}


def restriction(value):
    if isinstance(value, list):
        return ", ".join(restriction(option) for option in value)
    if isinstance(value, dict):
        return "; ".join(literal(name) + " requires " + restriction(rule)
                         for name, rule in value.items())
    if isinstance(value, str):
        return literal(value)
    return literal(json.dumps(value, ensure_ascii=True))


def schema_rows(node, path="$", requirement=""):
    """Preserve nested values, Boolean schemas and every distinct conditional branch."""
    if isinstance(node, bool):
        yield path, requirement or "rule", "allowed" if node else "forbidden"
        return
    kinds = node.get("type", [])
    if isinstance(kinds, str):
        kinds = [kinds]
    traits = [literal(key) + " " + restriction(value)
              for key, value in node.items() if key not in ANNOTATIONS]
    name = ", ".join(kinds) or "schema"
    if requirement:
        name = f"{name}, {requirement}"
    yield path, name, r"; ".join(traits)
    for key, child in node.items():
        if key in DICTIONARIES:
            for field, shape in child.items():
                field_path = f"{path}.{field}" if key == "properties" else f"{path}.{key}.{field}"
                required = ""
                if key == "properties":
                    required = "required" if field in node.get("required", []) else "optional"
                yield from schema_rows(shape, field_path, required)
        elif key in ALTERNATIVES:
            for index, shape in enumerate(child, start=1):
                yield from schema_rows(shape, f"{path}.{key}[{index}]")
        elif key in SINGLE:
            child_path = f"{path}[]" if key == "items" else f"{path}.{key}"
            yield from schema_rows(child, child_path)


def wire_table(slug, schema, version):
    label = f"tab:wire-{slug}"
    literal_comment = " % voice-ok: exact wire identifier or LaTeX label" if "receipt" in slug else ""
    yield (rf"Table~\ref{{{label}}} gives the field paths admitted by {literal(slug)} "
           f"({literal(version)}).{literal_comment}")
    yield r"\begingroup\footnotesize"
    yield (
        r"\begin{longtable}{@{}>{\raggedright\arraybackslash}p{.41\textwidth}"
        r">{\raggedright\arraybackslash}p{.15\textwidth}"
        r">{\raggedright\arraybackslash}p{.38\textwidth}@{}}"
    )
    yield (r"\caption{Schema-derived field paths and structural restrictions for the "
           r"indicated learning boundary, including nested values, permitted branches "
           rf"and optional fields.}}\label{{{label}}}\\" + literal_comment)
    yield r"\toprule Field path & JSON type & Structural restrictions \\\midrule\endfirsthead"
    yield r"\toprule Field path & JSON type & Structural restrictions \\\midrule\endhead"
    yield r"\bottomrule\endfoot"
    for field_path, kind, limits in schema_rows(schema):
        row = f"{literal(field_path)} & {kind} & {limits}" + r" \\"
        if re.search(r"\b(?:campaign|receipt)s?\b", row, re.IGNORECASE):
            row += " % voice-ok: exact schema value"
        yield row
    yield r"\end{longtable}\endgroup"
    yield ""


def render():
    lines = ["% Generated by generate_learning_fields.py from the catalog and exact LF schema bytes."]
    for slug, (path, version) in schema_catalog().items():
        raw = path.read_bytes().replace(b"\r\n", b"\n")
        lines.append(f"% {path.name} sha256 {hashlib.sha256(raw).hexdigest()}")
        lines.extend(wire_table(slug, json.loads(raw), version))
    return "\n".join(lines)


def verify_projection():
    catalog = schema_catalog()
    expected_labels = {slug: f"sec:wire-{slug}" for slug in catalog}
    coverage = json.loads(COVERAGE.read_text(encoding="utf-8"))
    if coverage.get("learning_contracts") != expected_labels:
        raise ValueError("Report learning coverage must map each schema to its own exact section.")
    sources = [HERE / "learning-input-contracts.tex", HERE / "learning-evidence-contracts.tex"]
    prose = "\n".join(source.read_text(encoding="utf-8") for source in sources)
    labels = re.findall(r"\\subsection\{[^}\n]+\}\\label\{([^}\n]+)\}", prose)
    if sorted(labels) != sorted(expected_labels.values()):
        raise ValueError("Report learning coverage labels are missing, duplicate or unexpected.")
    if TARGET.read_text(encoding="utf-8") != render():
        raise ValueError("The report's learning field appendix differs from the catalog or schemas.")
    return len(catalog)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="Regenerate the committed LaTeX projection.")
    args = parser.parse_args()
    expected = render()
    if args.write:
        TARGET.write_text(expected, encoding="utf-8", newline="\n")
    print(f"Learning fields: {verify_projection()} schemas checked.")


if __name__ == "__main__":
    main()
