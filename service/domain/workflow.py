"""Wire each guide's actions through the same transactional operator interface."""
from . import audiences, decisions, desk, index, releases, shifts


def configure(db):
    releases.configure(db)
    audiences.configure(db)
    index.configure(db)
    desk.configure(db)
    shifts.configure(db)


def stage(db, data):
    return releases.stage(db, data, decisions.validate, index.write)


ACTIONS = {
    "open-evidence-shelf": releases.create,
    "advance-evidence-clock": releases.advance,
    "edition-change-summary": releases.edition_changes,
    "stage-paper-proof-edition": stage,
    "publish-paper-proof-edition": releases.publish,
    "register-audience": audiences.grant,
    "revoke-audience": audiences.revoke,
    "show-audience": audiences.inspect,
    "check-audience-export": audiences.check_export,
    "review-audience-transfer": audiences.review_transfer,
    "reader-epoch-history": audiences.replay_summary,
    "compare-audience-epoch": audiences.profile_change,
    "decide-paper-equivalence": index.answer,
    "verify-reference": index.verify,
    "recheck-proof-set": index.compare_proof_set,
    "diagnose-paper-paired-retest": index.reconcile,
    "compare-evidence-questions": index.compare,
    "explain-retrieved-excerpts": index.explain,
    "open-paper-proof-question": desk.open_file,
    "refine-evidence-question": desk.follow,
    "read-current-evidence": desk.reread,
    "list-evidence-turns": desk.recent_turns,
    "record-evidence-diagnostic": desk.record_diagnostic,
    "diagnostic-run-history": desk.diagnostic_timeline,
    "prepare-evidence-copy": desk.prepare,
    "issue-evidence-copy": desk.issue,
    "withdraw-evidence-copy": desk.withdraw,
    "open-receipt-shift": shifts.open_batch,
    "close-receipt-shift": shifts.close_batch,
    "reconcile-receipt-shift": shifts.reconcile_batch,
    "file-settlement-statement": shifts.file_batch_statement,
    "declare-settlement-quota": shifts.set_batch_quota,
    "publish-shift-report": shifts.publish_batch_report,
    "read-shift-report": shifts.read_batch_report,
    "read-operation-book": shifts.read_operation_book,
    "read-receipt-events": shifts.read_receipt_events,
    "read-receipt-status": shifts.receipt_status,
    "list-shift-reports": shifts.list_batch_reports,
    "issue-receipt": shifts.issue_receipt,
    "withdraw-receipt": shifts.withdraw_receipt,
    "correct-receipt": shifts.correct_receipt,
}
# Short aliases keep the operation book convenient without changing behaviour.
ACTIONS |= {
    "open-shift": shifts.open_batch,
    "close-shift": shifts.close_batch,
    "reconcile-shift": shifts.reconcile_batch,
    "file-statement": shifts.file_batch_statement,
    "set-settlement-quota": shifts.set_batch_quota,
    "read-report": shifts.read_batch_report,
    "list-reports": shifts.list_batch_reports,
    "operation-book": shifts.read_operation_book,
    "receipt-events": shifts.read_receipt_events,
    "receipt-status": shifts.receipt_status,
}

REPLAY_ACTIONS = set()
