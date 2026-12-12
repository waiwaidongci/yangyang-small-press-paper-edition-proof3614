"""Use structured domain evidence and preserve exact quoted provenance."""
from . import releases


def common_record(raw, required):
    releases.fields(raw, ("heading", "quotation", *required))
    return {"heading": releases.text(raw["heading"], 150), "quotation": releases.text(raw["quotation"], 1800)}


def common_query(raw, required):
    releases.fields(raw, ("words", *required))
    value = raw["words"]
    if not isinstance(value, str) or len(value) > 160:
        raise ValueError("words must be a string up to 160 characters")
    return {"words": releases.text(value, 160) if value.strip() else ""}


def choice(raw, choices):
    if raw not in choices:
        raise ValueError("Unknown value. Expected one of " + ", ".join(choices))
    return raw


def keys(raw, parser=releases.key, minimum=1, maximum=20):
    if not isinstance(raw, list) or not minimum <= len(raw) <= maximum:
        raise ValueError(f"Use between {minimum} and {maximum} list entries")
    normalized = [parser(item) for item in raw]
    if len(set(normalized)) != len(normalized):
        raise ValueError("Duplicate list entry")
    return sorted(normalized)


def interval(raw, low=0, high=3600):
    if not isinstance(raw, list) or len(raw) != 2:
        raise ValueError("Use a two-endpoint interval")
    left = releases.integer(raw[0], low, high - 1)
    return [left, releases.integer(raw[1], left + 1, high)]


def result(status, issuable, **details):
    return {"state": status, "issuable": issuable} | details


def unverified():
    return result("evidence_unavailable", False), []


def compile_answer(query, ranked, reader, channel, hidden, clock):
    decision, citations = decide(query, ranked, reader, channel, hidden, clock)
    eligible = {row["document"]: row for _, row in ranked}
    distinct = {row["document"]: row for row in citations}
    if any(eligible.get(name) != row for name, row in distinct.items()):
        raise RuntimeError("Citation must come from the visible evidence set")
    if len(distinct) > 64:
        return result("refinement_required", False), []
    if decision["issuable"] and not distinct:
        raise RuntimeError("An issuable decision requires at least one citation")
    return decision, list(distinct.values())


def union_spans(spans):
    """Coalesce ordered, half-open intervals for observed coverage and gap checks."""
    merged = []
    for left, right in sorted(spans):
        if merged and left <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], right)
        else:
            merged.append([left, right])
    return merged


def span_length(spans):
    return sum(right - left for left, right in spans)


def intersection(first, second):
    left, right = max(first[0], second[0]), min(first[1], second[1])
    return [left, right] if left < right else None


def diagnosis(metric, expected, observed, checks):
    return {"metric": metric, "expected": expected, "observed": observed,
            "failed": [name for name, valid in checks if not valid]}

KINDS = ("contract", "measurement", "signoff")
CHANNELS = ("production-desk", "printer-handoff")
GRADES = ("reader-proof", "production-proof", "final-print")


def _measurements(raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= 24:
        raise ValueError("A lab slip contains one to 24 paired measurements")
    result = []
    for item in raw:
        releases.fields(item, ("sample", "gsm", "caliper_um"))
        value = {"sample": releases.key(item["sample"]), "gsm": releases.integer(item["gsm"], 40, 600),
                 "caliper_um": releases.integer(item["caliper_um"], 30, 1200)}
        result.append(value)
    return sorted(result, key=lambda row: (row["sample"], row["gsm"], row["caliper_um"]))


def validate(raw):
    base = common_record(raw, ("press", "title", "issue", "lot", "kind", "details"))
    kind = choice(raw["kind"], KINDS)
    detail = raw["details"]
    if kind == "contract":
        releases.fields(detail, ("gsm", "caliper_um", "min_samples", "grade"))
        cleaned = {"gsm": interval(detail["gsm"], 40, 601), "caliper_um": interval(detail["caliper_um"], 30, 1201),
                   "min_samples": releases.integer(detail["min_samples"], 2, 40), "grade": choice(detail["grade"], GRADES)}
    elif kind == "measurement":
        releases.fields(detail, ("retest", "pairs"))
        cleaned = {"retest": releases.integer(detail["retest"], 1, 1000), "pairs": _measurements(detail["pairs"])}
    else:
        releases.fields(detail, ("retest", "grade", "reviewer"))
        cleaned = {"retest": releases.integer(detail["retest"], 1, 1000), "grade": choice(detail["grade"], GRADES),
                   "reviewer": releases.key(detail["reviewer"])}
    return base | {name: releases.key(raw[name]) for name in ("press", "title", "issue", "lot")} | {"kind": kind, "details": cleaned}


def query(raw):
    base = common_query(raw, ("press", "title", "issue", "lot", "requested_grade"))
    return base | {name: releases.key(raw[name]) for name in ("press", "title", "issue", "lot")} | {
        "requested_grade": choice(raw["requested_grade"], GRADES)}


def search_fields(record):
    return [(record["title"], 6), (record["issue"], 5), (record["lot"], 7), (record["press"], 4), (record["kind"], 2)]


def relevance(question, row, clock):
    if any(question[key] != row[key] for key in ("press", "title", "issue", "lot")):
        return None
    return 2 if row["kind"] == "contract" else row["details"]["retest"] + 2


def narrow(scored):
    return scored


def _sample_report(config, measurements, marks, requested_grade):
    samples = {}
    for row in measurements:
        for pair in row["payload"]["details"]["pairs"]:
            samples.setdefault(pair["sample"], []).append((pair["gsm"], pair["caliper_um"]))
    duplicate = sum(len(values) - 1 for values in samples.values())
    low_gsm, high_gsm = config["gsm"]
    low_caliper, high_caliper = config["caliper_um"]
    observed = {"pairs": len(samples), "duplicate_pairs": duplicate,
                "out_of_band": sorted(sample for sample, values in samples.items() if any(
                    not (low_gsm <= gsm < high_gsm and low_caliper <= caliper < high_caliper)
                    for gsm, caliper in values)),
                "qualified_reviewers": len({entry["reviewer"] for entry in marks if GRADES.index(entry["grade"]) >= requested_grade})}
    expected = {"minimum_pairs": config["min_samples"], "gsm_band": config["gsm"], "caliper_band_um": config["caliper_um"],
                "required_grade": GRADES[requested_grade], "minimum_reviewers": 1}
    return diagnosis("paired-paper-retest-equivalence", expected, observed, [
        ("sample_count", observed["pairs"] >= config["min_samples"]),
        ("duplicate_pair", observed["duplicate_pairs"] == 0),
        ("paired_tolerances", not observed["out_of_band"]),
        ("signoff_grade", observed["qualified_reviewers"] > 0),
    ])


def decide(question, ranked, reader, channel, hidden, clock):
    if channel not in CHANNELS or hidden or not ranked:
        return unverified()
    groups = {name: [] for name in KINDS}
    for _, row in ranked:
        groups[row["payload"]["kind"]].append(row)
    if len(groups["contract"]) != 1 or not groups["measurement"]:
        return result("contract_retest_incomplete", False), groups["contract"] + groups["measurement"]
    contract = groups["contract"][0]
    config = contract["payload"]["details"]
    revision = max(row["payload"]["details"]["retest"] for row in groups["measurement"])
    measurements = [row for row in groups["measurement"] if row["payload"]["details"]["retest"] == revision]
    signatures = [row for row in groups["signoff"] if row["payload"]["details"]["retest"] == revision]
    needed = max(GRADES.index(question["requested_grade"]), GRADES.index(config["grade"]))
    metrics = _sample_report(config, measurements, [row["payload"]["details"] for row in signatures], needed)
    cited = [contract, *measurements, *signatures]
    if metrics["failed"]:
        return result("paper_equivalence_hold", False, retest=revision, diagnostic=metrics), cited
    return result("paper_release_ready", True, lot=question["lot"], retest=revision, grade=GRADES[needed], diagnostic=metrics), cited
