"""Receipt shifts, actual-issue ledgers and privacy-preserving settlement reports.

A shift owns a fixed set of prepared receipt numbers.  Every successful issue is
written to the shift ledger at most once, so retrying an issue never inflates the
settled quantity.  After a shift closes, both parties may file settlement
statements: each statement circles a subset of the shift's receipt numbers and is
published together with the exact issued count only when it is approved for
settlement.  Approvals are chosen so that the published circled numbers and
counts never let a reader deduce whether any individual receipt number was
issued: for every receipt, both "issued" and "not issued" must remain possible in
some complete issuance scenario that explains every published number.
"""
from __future__ import annotations

import json

from ..codec import encode
from ..errors import ServiceError
from . import audiences, releases


PRINTER = "printer"
PUBLISHER = "publisher"
PARTIES = (PRINTER, PUBLISHER)
PARTY_NAMES = {
    "printer": PRINTER, "press": PRINTER, "print-shop": PRINTER,
    "printing-house": PRINTER, "印厂": PRINTER,
    "publisher": PUBLISHER, "publishing-house": PUBLISHER, "出版社": PUBLISHER,
}

OPEN, CLOSED = "open", "closed"
MAX_RECEIPTS = 12
MAX_STATEMENTS_PER_CYCLE = 20

# Input spellings accepted by the public actions.  Canonical names come first.
ALIASES = {
    "shift": ("shift", "batch", "shift_id", "batch_id"),
    "cycle": ("cycle", "period", "round", "cycle_no", "period_no"),
    "party": ("party", "side"),
    "receipts": ("receipts", "circled", "numbers", "receipt_numbers"),
    "statement": ("statement", "slip", "form", "statement_id", "slip_id"),
    "minimum": ("minimum", "at_least", "target", "quota"),
    "receipt": ("receipt", "copy", "receipt_no"),
    "correction": ("correction", "revision", "correction_id"),
    "shelf": ("shelf",),
    "actor": ("actor", "reader", "user", "clerk"),
    "channel": ("channel",),
}
_KNOWN = {name for names in ALIASES.values() for name in names}


def party(value):
    if not isinstance(value, str):
        raise ValueError("Expected a settlement party")
    found = PARTY_NAMES.get(value.strip().casefold())
    if found is None:
        raise ValueError("Settlement party must be printer or publisher")
    return found


def configure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS receipt_shifts (
        id TEXT PRIMARY KEY,
        shelf TEXT NOT NULL REFERENCES live_shelf(id),
        status TEXT NOT NULL CHECK(status IN ('open','closed')),
        opened_clock INTEGER NOT NULL,
        closed_clock INTEGER
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS shift_receipts (
        receipt TEXT PRIMARY KEY,
        shift TEXT NOT NULL REFERENCES receipt_shifts(id),
        position INTEGER NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS shift_issues (
        receipt TEXT PRIMARY KEY REFERENCES shift_receipts(receipt),
        shift TEXT NOT NULL REFERENCES receipt_shifts(id),
        issued_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS shift_statements (
        id TEXT PRIMARY KEY,
        shift TEXT NOT NULL REFERENCES receipt_shifts(id),
        cycle INTEGER NOT NULL,
        party TEXT NOT NULL CHECK(party IN ('printer','publisher')),
        circled TEXT NOT NULL,
        assignments TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS shift_cycles (
        shift TEXT NOT NULL REFERENCES receipt_shifts(id),
        cycle INTEGER NOT NULL,
        payload TEXT NOT NULL,
        PRIMARY KEY(shift,cycle)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS shift_quotas (
        shift TEXT NOT NULL REFERENCES receipt_shifts(id),
        cycle INTEGER NOT NULL,
        party TEXT NOT NULL CHECK(party IN ('printer','publisher')),
        minimum INTEGER NOT NULL,
        PRIMARY KEY(shift,cycle,party)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS shift_approvals (
        shift TEXT NOT NULL REFERENCES receipt_shifts(id),
        cycle INTEGER NOT NULL,
        statement TEXT NOT NULL REFERENCES shift_statements(id),
        PRIMARY KEY(shift,cycle,statement)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS receipt_corrections (
        receipt TEXT PRIMARY KEY REFERENCES shift_receipts(receipt),
        shift TEXT NOT NULL REFERENCES receipt_shifts(id),
        correction TEXT NOT NULL,
        published_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS receipt_withdrawals (
        receipt TEXT PRIMARY KEY REFERENCES shift_receipts(receipt),
        shift TEXT NOT NULL REFERENCES receipt_shifts(id),
        withdrawn_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS shift_attempts (
        shift TEXT NOT NULL REFERENCES receipt_shifts(id),
        receipt TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(shift,receipt)
    )""")


# --- input handling ---------------------------------------------------------

def canonical(raw):
    if not isinstance(raw, dict):
        raise ValueError("Expected an object")
    value = {}
    for name, names in ALIASES.items():
        present = [candidate for candidate in names if candidate in raw]
        if len(present) > 1:
            raise ValueError(f"Use one spelling of {name}")
        if present:
            value[name] = raw[present[0]]
    unknown = sorted(set(raw) - _KNOWN)
    if unknown:
        raise ValueError(f"Unknown fields {unknown}")
    return value


def _require(value, names):
    missing = [name for name in names if name not in value]
    if missing:
        raise ValueError(f"Missing fields {missing}")
    return value


def _shift(db, name):
    row = db.execute("SELECT * FROM receipt_shifts WHERE id=?", (releases.key(name),)).fetchone()
    if row is None:
        raise ServiceError(404, "shift_unknown", "Receipt shift is unavailable")
    return dict(row)


def _cycle(value):
    return releases.integer(value, 1, 1000000)


def _receipts(raw, maximum=MAX_RECEIPTS):
    if not isinstance(raw, list) or not 1 <= len(raw) <= maximum:
        raise ValueError(f"Use between one and {maximum} receipt numbers")
    values = [releases.key(item) for item in raw]
    if len(set(values)) != len(values):
        raise ValueError("Duplicate receipt number")
    return values


def _shelf_for(db, data):
    if "shelf" in data:
        return releases.head(db, data["shelf"])
    rows = db.execute("SELECT id FROM live_shelf ORDER BY id LIMIT 2").fetchall()
    if len(rows) != 1:
        raise ValueError("Name the evidence shelf")
    return releases.head(db, rows[0]["id"])


def _shift_shelf(db, shift):
    return releases.head(db, shift["shelf"])


def _registered(db, shift):
    return [row["receipt"] for row in db.execute(
        "SELECT receipt FROM shift_receipts WHERE shift=? ORDER BY position", (shift,))]


# --- shift lifecycle --------------------------------------------------------

def open_shift(db, data):
    data = canonical(data)
    _require(data, ("shift", "receipts"))
    shift, shelf = releases.key(data["shift"]), _shelf_for(db, data)
    if "actor" in data:
        audiences.require(db, shelf, data["actor"], data.get("channel"))
    receipts = _receipts(data["receipts"])
    row = db.execute("SELECT * FROM receipt_shifts WHERE id=?", (shift,)).fetchone()
    if row is not None:
        stored = _registered(db, shift)
        if (row["shelf"], row["status"], stored) != (shelf["id"], OPEN, receipts):
            raise ServiceError(409, "shift_conflict", "Shift identifier belongs to another opening")
        return {"shift": shift, "status": OPEN, "receipts": stored, "replayed": True}
    for receipt in receipts:
        other = db.execute("SELECT shift FROM shift_receipts WHERE receipt=?", (receipt,)).fetchone()
        if other is not None:
            raise ServiceError(409, "receipt_assigned", "Receipt number already belongs to a shift")
    db.execute("INSERT INTO receipt_shifts VALUES(?,?,?,?,NULL)",
               (shift, shelf["id"], OPEN, shelf["clock"]))
    db.executemany("INSERT INTO shift_receipts VALUES(?,?,?)",
                   ((receipt, shift, position) for position, receipt in enumerate(receipts)))
    return {"shift": shift, "status": OPEN, "receipts": receipts, "replayed": False}


def close_shift(db, data):
    data = canonical(data)
    _require(data, ("shift",))
    shift = _shift(db, data["shift"])
    if shift["status"] == CLOSED:
        return {"shift": shift["id"], "status": CLOSED, "changed": False}
    shelf = _shift_shelf(db, shift)
    db.execute("UPDATE receipt_shifts SET status=?,closed_clock=? WHERE id=?",
               (CLOSED, shelf["clock"], shift["id"]))
    return {"shift": shift["id"], "status": CLOSED, "changed": True}


def record_issue(db, receipt):
    """Write one receipt to its shift ledger at most once.

    Called from the issue workflow.  A receipt that belongs to no shift is left
    untouched so unrelated workflows keep working.
    """
    receipt = releases.key(receipt)
    row = db.execute("SELECT shift FROM shift_receipts WHERE receipt=?", (receipt,)).fetchone()
    if row is None:
        return
    shift = db.execute("SELECT status FROM receipt_shifts WHERE id=?", (row["shift"],)).fetchone()
    if shift["status"] != OPEN:
        raise ServiceError(409, "shift_closed", "The receipt shift is closed for issuance")
    if db.execute("SELECT 1 FROM receipt_corrections WHERE receipt=?", (receipt,)).fetchone():
        raise ServiceError(409, "receipt_corrected", "A published correction stops this receipt")
    db.execute("INSERT OR IGNORE INTO shift_issues(receipt,shift) VALUES(?,?)",
               (receipt, row["shift"]))


def _issued(db, shift):
    return {row["receipt"] for row in db.execute(
        "SELECT receipt FROM shift_issues WHERE shift=?", (shift,))}


def reconcile_shift(db, data):
    """Internal ledger: per-number issuance and the shift total."""
    data = canonical(data)
    _require(data, ("shift",))
    shift = _shift(db, data["shift"])
    rows = db.execute("""SELECT r.receipt,i.issued_at FROM shift_receipts r
                         LEFT JOIN shift_issues i ON i.receipt=r.receipt
                         WHERE r.shift=? ORDER BY r.position""", (shift["id"],)).fetchall()
    ledger = [{"receipt": row["receipt"], "issued": row["issued_at"] is not None,
               "issued_at": row["issued_at"]} for row in rows]
    return {"shift": shift["id"], "status": shift["status"], "ledger": ledger,
            "issued_count": sum(item["issued"] for item in ledger),
            "receipt_count": len(ledger), "closed_clock": shift["closed_clock"]}


# --- settlement statements and quotas ---------------------------------------

def _assignment_set(receipts, circled, issued):
    """Set of issuance bitmasks that give this statement its actual issued count."""
    members = [index for index, receipt in enumerate(receipts) if receipt in set(circled)]
    member_mask = sum(1 << index for index in members)
    count = sum(issued[index] for index in members)
    chosen = 0
    for mask in range(1 << len(receipts)):
        if (mask & member_mask).bit_count() == count:
            chosen |= 1 << mask
    return chosen


def file_statement(db, data):
    data = canonical(data)
    _require(data, ("shift", "cycle", "statement", "party", "receipts"))
    shift = _shift(db, data["shift"])
    if shift["status"] != CLOSED:
        raise ServiceError(409, "shift_open", "Close the shift before filing statements")
    cycle, statement, owner = _cycle(data["cycle"]), releases.key(data["statement"]), party(data["party"])
    circled = sorted(_receipts(data["receipts"]))
    registered = _registered(db, shift["id"])
    if any(receipt not in set(registered) for receipt in circled):
        raise ServiceError(422, "receipt_unknown", "A statement may only circle this shift's receipts")
    if db.execute("SELECT 1 FROM shift_cycles WHERE shift=? AND cycle=?",
                  (shift["id"], cycle)).fetchone():
        raise ServiceError(409, "cycle_published", "That report cycle is already published")
    previous = db.execute("SELECT * FROM shift_statements WHERE id=?", (statement,)).fetchone()
    if previous is not None:
        if (previous["shift"], previous["cycle"], previous["party"],
                json.loads(previous["circled"])) != (shift["id"], cycle, owner, circled):
            raise ServiceError(409, "statement_conflict", "Statement identifier already has other contents")
        return {"statement": statement, "shift": shift["id"], "cycle": cycle,
                "party": owner, "circled": circled, "replayed": True}
    issued_set = _issued(db, shift["id"])
    issued = [1 if receipt in issued_set else 0 for receipt in registered]
    assignments = _assignment_set(registered, circled, issued)
    db.execute("INSERT INTO shift_statements VALUES(?,?,?,?,?,?)",
               (statement, shift["id"], cycle, owner, encode(circled), str(assignments)))
    return {"statement": statement, "shift": shift["id"], "cycle": cycle,
            "party": owner, "circled": circled, "replayed": False}


def declare_quota(db, data):
    data = canonical(data)
    _require(data, ("shift", "cycle", "party", "minimum"))
    shift, cycle, owner = _shift(db, data["shift"]), _cycle(data["cycle"]), party(data["party"])
    minimum = releases.integer(data["minimum"], 0, MAX_STATEMENTS_PER_CYCLE)
    if db.execute("SELECT 1 FROM shift_cycles WHERE shift=? AND cycle=?",
                  (shift["id"], cycle)).fetchone():
        raise ServiceError(409, "cycle_published", "That report cycle is already published")
    previous = db.execute("SELECT minimum FROM shift_quotas WHERE shift=? AND cycle=? AND party=?",
                          (shift["id"], cycle, owner)).fetchone()
    db.execute("""INSERT INTO shift_quotas VALUES(?,?,?,?)
                  ON CONFLICT(shift,cycle,party) DO UPDATE SET minimum=excluded.minimum""",
               (shift["id"], cycle, owner, minimum))
    return {"shift": shift["id"], "cycle": cycle, "party": owner, "minimum": minimum,
            "changed": previous is None or previous["minimum"] != minimum}


# --- privacy-preserving approval --------------------------------------------

def _members(assignments):
    while assignments:
        low = assignments & -assignments
        yield low.bit_length() - 1
        assignments ^= low


def _admission_patterns(count):
    """Bitmasks selecting ledger vectors in which one receipt is issued."""
    total = 1 << count
    patterns = []
    for index in range(count):
        pattern = 0
        for mask in range(total):
            if (mask >> index) & 1:
                pattern |= 1 << mask
        patterns.append(pattern)
    return patterns


def _private(assignments, count, patterns=None):
    """Every receipt must admit both issued and unissued scenarios.

    ``assignments`` has one bit per possible shift issuance vector.  A receipt is
    always issued exactly when every admitted vector has its bit set; it is never
    issued when none has it.  Either case would single the receipt out.
    """
    if assignments == 0:
        return False
    admitted = assignments.bit_count()
    patterns = patterns or _admission_patterns(count)
    for pattern in patterns:
        issued = (assignments & pattern).bit_count()
        if issued == 0 or issued == admitted:
            return False
    return True


def _prior_assignments(db, shift):
    count = len(_registered(db, shift["id"]))
    assignments = (1 << (1 << count)) - 1
    for row in db.execute("""SELECT s.assignments FROM shift_approvals a
                             JOIN shift_statements s ON s.id=a.statement WHERE a.shift=?""",
                          (shift["id"],)):
        assignments &= int(row["assignments"])
    return assignments


def _choose(db, shift, new, quotas):
    """Pick the statements to publish with their exact counts.

    A publication is a settlement, so it should be as complete as confidentiality
    allows: among all statement sets that keep every receipt ambiguous, prefer one
    that meets both declared minimums; then settle as many statements as possible.
    A set is never left dominated when another set would settle more for one party
    and no less for the other.
    """
    count = len(_registered(db, shift["id"]))
    patterns = _admission_patterns(count)
    base = _prior_assignments(db, shift)
    sets = [int(item["assignments"]) for item in new]
    if len(new) > 12:
        # Greedy fallback for unusually wide cycles: keep statements while privacy holds.
        chosen, running = [], base
        for index, item in enumerate(new):
            candidate = running & sets[index]
            if _private(candidate, count, patterns):
                chosen.append(item)
                running = candidate
        return chosen
    feasible = []
    for selection in range(1 << len(new)):
        members = [index for index in range(len(new)) if selection >> index & 1]
        assignments = base
        for index in members:
            assignments &= sets[index]
        if not _private(assignments, count, patterns):
            continue
        stats = {PRINTER: 0, PUBLISHER: 0}
        for index in members:
            stats[new[index]["party"]] += 1
        feasible.append((stats[PRINTER], stats[PUBLISHER],
                         tuple(sorted(new[index]["id"] for index in members))))
    if not feasible:
        return []
    both = [item for item in feasible
            if item[0] >= quotas[PRINTER] and item[1] >= quotas[PUBLISHER]]
    if both:
        pool = both
    else:
        # One minimum is unreachable.  Never stop there: settle that side as fully
        # as possible while the other keeps at least its own minimum.
        col = {PRINTER: 0, PUBLISHER: 1}
        others = [name for name in PARTIES if name != _unreachable(feasible, quotas)]
        reachable = [item for item in feasible
                     if all(item[col[name]] >= quotas[name] for name in others)]
        unmet = _unreachable(feasible, quotas)
        top = max(item[col[unmet]] for item in reachable) if reachable else 0
        pool = [item for item in reachable if item[col[unmet]] == top] or _frontier(feasible)
    # Settle as many statements as possible, then split them as evenly as possible.
    highest = max(item[0] + item[1] for item in pool)
    pool = [item for item in pool if item[0] + item[1] == highest]
    balanced = max(min(item[0], item[1]) for item in pool)
    pool = [item for item in pool if min(item[0], item[1]) == balanced]
    ids = set(min(item[2] for item in pool))
    return [item for item in new if item["id"] in ids]


def _unreachable(feasible, quotas):
    """The party whose declared minimum no confidential publication can meet."""
    columns = {PRINTER: 0, PUBLISHER: 1}
    for name in PARTIES:
        if max(item[columns[name]] for item in feasible) < quotas[name]:
            return name
    # Both are individually reachable but not together; favour the one asking for more.
    return PRINTER if quotas[PRINTER] >= quotas[PUBLISHER] else PUBLISHER


def _frontier(feasible):
    """Points where no other feasible choice settles more for one party and no less for the other."""
    return [point for point in feasible if not any(
        other[0] >= point[0] and other[1] >= point[1]
        and (other[0], other[1]) != (point[0], point[1]) for other in feasible)]


def publish_report(db, data):
    data = canonical(data)
    _require(data, ("shift", "cycle"))
    shift, cycle = _shift(db, data["shift"]), _cycle(data["cycle"])
    if shift["status"] != CLOSED:
        raise ServiceError(409, "shift_open", "Close the shift before publishing its report")
    published = db.execute("SELECT payload FROM shift_cycles WHERE shift=? AND cycle=?",
                           (shift["id"], cycle)).fetchone()
    if published is not None:
        return json.loads(published["payload"]) | {"replayed": True}
    new = [dict(row) for row in db.execute(
        "SELECT * FROM shift_statements WHERE shift=? AND cycle=? ORDER BY id",
        (shift["id"], cycle)).fetchall()]
    if not new:
        raise ServiceError(422, "no_statements", "No settlement statements were filed for this cycle")
    quotas = {PRINTER: 0, PUBLISHER: 0}
    for row in db.execute("SELECT party,minimum FROM shift_quotas WHERE shift=? AND cycle=?",
                          (shift["id"], cycle)):
        quotas[row["party"]] = row["minimum"]
    chosen = _choose(db, shift, new, quotas)
    approved = {item["id"] for item in chosen}
    issued = _issued(db, shift["id"])
    statements = []
    for statement in new:
        circled = json.loads(statement["circled"])
        settled = statement["id"] in approved
        statements.append({
            "statement": statement["id"], "party": statement["party"], "circled": circled,
            "settled": settled,
            "issued_count": sum(receipt in issued for receipt in circled) if settled else None,
        })
    for item in chosen:
        db.execute("INSERT OR IGNORE INTO shift_approvals VALUES(?,?,?)",
                   (shift["id"], cycle, item["id"]))
    settled_rows = [item for item in statements if item["settled"]]
    payload = {
        "shift": shift["id"], "cycle": cycle, "statements": statements,
        "printer_settled": sum(item["issued_count"] for item in settled_rows if item["party"] == PRINTER),
        "publisher_settled": sum(item["issued_count"] for item in settled_rows if item["party"] == PUBLISHER),
        "printer_quota": quotas[PRINTER], "publisher_quota": quotas[PUBLISHER],
        # An unmet minimum is explicitly visible so the service never claims more
        # settlement than it could privately deliver.
        "printer_unsettled": max(0, quotas[PRINTER] - sum(
            1 for item in settled_rows if item["party"] == PRINTER)),
        "publisher_unsettled": max(0, quotas[PUBLISHER] - sum(
            1 for item in settled_rows if item["party"] == PUBLISHER)),
        "receipt_numbers": len({receipt for item in statements for receipt in item["circled"]}),
    }
    db.execute("INSERT INTO shift_cycles VALUES(?,?,?)", (shift["id"], cycle, encode(payload)))
    return payload | {"replayed": False}


def read_report(db, data):
    data = canonical(data)
    _require(data, ("shift", "cycle", "actor"))
    shift = _shift(db, data["shift"])
    audiences.require(db, _shift_shelf(db, shift), data["actor"], data.get("channel"))
    row = db.execute("SELECT payload FROM shift_cycles WHERE shift=? AND cycle=?",
                     (shift["id"], _cycle(data["cycle"]))).fetchone()
    if row is None:
        raise ServiceError(404, "report_unknown", "That shift report cycle is unavailable")
    return json.loads(row["payload"])


def list_reports(db, data):
    data = canonical(data)
    _require(data, ("shift",))
    shift = _shift(db, data["shift"])
    cycles = [row["cycle"] for row in db.execute(
        "SELECT cycle FROM shift_cycles WHERE shift=? ORDER BY cycle", (shift["id"],))]
    return {"shift": shift["id"], "status": shift["status"], "cycles": cycles}


# --- action entry points ----------------------------------------------------

def open_batch(db, raw):
    return open_shift(db, raw)


def close_batch(db, raw):
    return close_shift(db, raw)


def reconcile_batch(db, raw):
    return reconcile_shift(db, raw)


def file_batch_statement(db, raw):
    return file_statement(db, raw)


def set_batch_quota(db, raw):
    return declare_quota(db, raw)


def publish_batch_report(db, raw):
    return publish_report(db, raw)


def read_batch_report(db, raw):
    return read_report(db, raw)


def list_batch_reports(db, raw):
    return list_reports(db, raw)


# --- direct receipt issuance against the ledger -----------------------------

def _blocked(db, receipt):
    """A published correction stops a receipt from being issued."""
    if db.execute("SELECT 1 FROM receipt_corrections WHERE receipt=?", (receipt,)).fetchone():
        raise ServiceError(409, "receipt_corrected", "A published correction stops this receipt")


def issue_receipt(db, raw):
    """Issue a prepared receipt number, counting it at most once in its shift.

    This is the operation-book entry point used when receipts are issued outside
    the evidence-copy desk workflow.  A retry after the shift closed still
    returns the recorded result; it never issues or counts a new copy.
    """
    data = canonical(raw)
    _require(data, ("receipt",))
    receipt = releases.key(data["receipt"])
    row = db.execute("SELECT r.shift,s.status FROM shift_receipts r JOIN receipt_shifts s "
                     "ON s.id=r.shift WHERE r.receipt=?", (receipt,)).fetchone()
    if row is None:
        raise ServiceError(404, "receipt_unknown", "Receipt number is not registered with a shift")
    if _issued_once(db, row["shift"], receipt):
        db.execute("""INSERT INTO shift_attempts VALUES(?,?,1)
                      ON CONFLICT(shift,receipt) DO UPDATE SET attempts=attempts+1""",
                   (row["shift"], receipt))
        return {"receipt": receipt, "shift": row["shift"], "status": "issued", "replayed": True}
    if row["status"] != OPEN:
        raise ServiceError(409, "shift_closed", "The receipt shift is closed for issuance")
    _blocked(db, receipt)
    db.execute("""INSERT INTO shift_attempts VALUES(?,?,1)
                  ON CONFLICT(shift,receipt) DO UPDATE SET attempts=attempts+1""",
               (row["shift"], receipt))
    # Issuing the same number again after a withdrawal is a new physical copy.
    db.execute("DELETE FROM receipt_withdrawals WHERE receipt=?", (receipt,))
    db.execute("INSERT OR IGNORE INTO shift_issues(receipt,shift) VALUES(?,?)", (receipt, row["shift"]))
    return {"receipt": receipt, "shift": row["shift"], "status": "issued", "replayed": False}


def _issued_once(db, shift, receipt):
    return db.execute("SELECT 1 FROM shift_issues WHERE shift=? AND receipt=?",
                      (shift, receipt)).fetchone() is not None


def receipt_status(db, raw):
    """Per-number status for the internal book: issued, withdrawn or corrected."""
    data = canonical(raw)
    _require(data, ("receipt",))
    receipt = releases.key(data["receipt"])
    row = db.execute("SELECT shift FROM shift_receipts WHERE receipt=?", (receipt,)).fetchone()
    if row is None:
        raise ServiceError(404, "receipt_unknown", "Receipt number is not registered with a shift")
    issued = _issued_once(db, row["shift"], receipt)
    withdrawn = db.execute("SELECT 1 FROM receipt_withdrawals WHERE receipt=?",
                           (receipt,)).fetchone() is not None
    corrected = db.execute("SELECT correction FROM receipt_corrections WHERE receipt=?",
                           (receipt,)).fetchone()
    state = ("issued" if issued else "issued_withdrawn" if withdrawn else
             "corrected" if corrected else "prepared")
    return {"receipt": receipt, "shift": row["shift"], "state": state, "issued": issued,
            "withdrawn": withdrawn, "correction": corrected["correction"] if corrected else None}


def withdraw_receipt(db, raw):
    """Withdraw a receipt.

    Withdrawing before issuance means the copy never left, so it stays uncounted;
    withdrawing after issuance keeps the issued copy counted.  A later fresh issue
    is a new copy and counts again, so withdrawal itself never inflates a total.
    """
    data = canonical(raw)
    _require(data, ("receipt",))
    receipt = releases.key(data["receipt"])
    row = db.execute("SELECT r.shift,s.status FROM shift_receipts r JOIN receipt_shifts s "
                     "ON s.id=r.shift WHERE r.receipt=?", (receipt,)).fetchone()
    if row is None:
        raise ServiceError(404, "receipt_unknown", "Receipt number is not registered with a shift")
    issued = _issued_once(db, row["shift"], receipt)
    if not issued:
        if row["status"] != OPEN:
            raise ServiceError(409, "shift_closed", "The receipt shift is closed")
        db.execute("DELETE FROM shift_issues WHERE receipt=?", (receipt,))
        db.execute("INSERT OR IGNORE INTO receipt_withdrawals(receipt,shift) VALUES(?,?)",
                   (receipt, row["shift"]))
        return {"receipt": receipt, "shift": row["shift"], "status": "withdrawn",
                "counted": False, "changed": True}
    return {"receipt": receipt, "shift": row["shift"], "status": "issued_withdrawn",
            "counted": True, "changed": True}


def correct_receipt(db, raw):
    """Record a late correction for a receipt.

    A correction published before issuance blocks that receipt from ever being
    issued and keeps it uncounted.  A correction that arrives after issuance
    cannot undo the fact that a copy left, so the receipt stays counted.
    """
    data = canonical(raw)
    _require(data, ("receipt", "correction"))
    receipt = releases.key(data["receipt"])
    correction = releases.key(data["correction"])
    row = db.execute("SELECT r.shift,s.status FROM shift_receipts r JOIN receipt_shifts s "
                     "ON s.id=r.shift WHERE r.receipt=?", (receipt,)).fetchone()
    if row is None:
        raise ServiceError(404, "receipt_unknown", "Receipt number is not registered with a shift")
    issued = _issued_once(db, row["shift"], receipt)
    existing = db.execute("SELECT * FROM receipt_corrections WHERE receipt=?", (receipt,)).fetchone()
    if existing is not None:
        if existing["correction"] != correction:
            raise ServiceError(409, "correction_conflict", "Receipt already has another correction")
        return {"receipt": receipt, "shift": row["shift"], "correction": correction,
                "issued": issued, "counted": issued, "replayed": True}
    db.execute("INSERT INTO receipt_corrections(receipt,shift,correction) VALUES(?,?,?)",
               (receipt, row["shift"], correction))
    return {"receipt": receipt, "shift": row["shift"], "correction": correction,
            "issued": issued, "counted": issued, "replayed": False}


def read_operation_book(db, raw):
    """Operator view: the shift ledger plus the committed issue events behind it.

    Retries of one receipt are visible as repeated issue events, but the ledger
    and its total count that receipt once.  Like the internal reconciliation this
    is never included in a published shift report.
    """
    data = canonical(raw)
    _require(data, ("shift",))
    shift = _shift(db, data["shift"])
    ledger = reconcile_shift(db, {"shift": shift["id"]})
    attempts = {row["receipt"]: row["attempts"] for row in db.execute(
        "SELECT receipt,attempts FROM shift_attempts WHERE shift=?", (shift["id"],))}
    return {"shift": shift["id"], "status": shift["status"],
            "ledger": [item | {"attempts": attempts.get(item["receipt"], 0)}
                       for item in ledger["ledger"]],
            "issued_count": ledger["issued_count"], "receipt_count": ledger["receipt_count"]}


def read_receipt_events(db, raw):
    """Issue events recorded for one receipt, as the operation book shows them."""
    data = canonical(raw)
    _require(data, ("receipt",))
    receipt = releases.key(data["receipt"])
    row = db.execute("SELECT shift,attempts FROM shift_attempts WHERE receipt=?", (receipt,)).fetchone()
    if row is None:
        raise ServiceError(404, "receipt_unknown", "Receipt number is not registered with a shift")
    return {"receipt": receipt, "shift": row["shift"], "attempts": row["attempts"],
            "issued": _issued_once(db, row["shift"], receipt)}
