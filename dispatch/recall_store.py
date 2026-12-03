import json
from dataclasses import dataclass

from core import json_text
from dispatch.results import verified_outcome
from wire import Use


@dataclass(frozen=True, slots=True)
class Recall:
    recall_id: str
    edition_id: str
    seat: str
    code: int
    policy: str
    anchor_request_id: str
    separator_request_ids: tuple
    designated: str | None
    use: Use
    installed: bool
    refused: bool
    outcome: dict | None

    @property
    def selection(self):
        return (
            self.edition_id, self.seat, self.anchor_request_id,
            self.separator_request_ids, self.policy, self.designated,
        )


def initialize_recalls(connection):
    connection.execute('''
        CREATE TABLE IF NOT EXISTS recalls (
            recall_id TEXT PRIMARY KEY,
            edition_id TEXT NOT NULL REFERENCES editions (edition_id),
            seat TEXT NOT NULL,
            code INTEGER NOT NULL CHECK (code >= 0),
            policy TEXT NOT NULL,
            anchor_request_id TEXT NOT NULL,
            separator_request_ids TEXT NOT NULL,
            designated TEXT,
            use_payload TEXT NOT NULL,
            installed INTEGER NOT NULL CHECK (installed IN (0, 1)),
            refused INTEGER NOT NULL CHECK (refused IN (0, 1)),
            outcome TEXT
        )
    ''')
    connection.execute('CREATE INDEX IF NOT EXISTS recall_seat ON recalls (edition_id, seat)')


def _row_to_recall(row):
    return Recall(
        recall_id=row['recall_id'],
        edition_id=row['edition_id'],
        seat=row['seat'],
        code=row['code'],
        policy=row['policy'],
        anchor_request_id=row['anchor_request_id'],
        separator_request_ids=tuple(json.loads(row['separator_request_ids'])),
        designated=row['designated'],
        use=Use.parse(json.loads(row['use_payload'])),
        installed=bool(row['installed']),
        refused=bool(row['refused']),
        outcome=json.loads(row['outcome']) if row['outcome'] is not None else None,
    )


def get_recall(connection, recall_id):
    row = connection.execute('SELECT * FROM recalls WHERE recall_id = ?', (recall_id,)).fetchone()
    return _row_to_recall(row) if row is not None else None


def find_active_recall(connection, edition_id, seat):
    row = connection.execute('''
        SELECT * FROM recalls WHERE edition_id = ? AND seat = ? AND refused = 0
    ''', (edition_id, seat)).fetchone()
    return _row_to_recall(row) if row is not None else None


def list_active_recalls(connection, edition_id):
    rows = connection.execute('''
        SELECT * FROM recalls WHERE edition_id = ? AND refused = 0 ORDER BY recall_id
    ''', (edition_id,))
    return tuple(_row_to_recall(row) for row in rows)


def insert_recall(connection, recall):
    connection.execute('''
        INSERT INTO recalls (recall_id, edition_id, seat, code, policy, anchor_request_id,
                             separator_request_ids, designated, use_payload, installed, refused, outcome)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
    ''', (
        recall.recall_id, recall.edition_id, recall.seat, recall.code, recall.policy,
        recall.anchor_request_id, json_text(list(recall.separator_request_ids)), recall.designated,
        json_text(recall.use.to_dict()), int(recall.installed), int(recall.refused),
    ))


def mark_installed(connection, recall_id):
    connection.execute('UPDATE recalls SET installed = 1 WHERE recall_id = ?', (recall_id,))


def mark_refused(connection, recall_id):
    connection.execute('UPDATE recalls SET refused = 1 WHERE recall_id = ?', (recall_id,))


def store_recall_outcome(connection, recall_id, outcome):
    connection.execute(
        'UPDATE recalls SET outcome = ? WHERE recall_id = ?', (json_text(outcome), recall_id)
    )


def record_recall_report(connection, recall, report):
    candidate = verified_outcome(recall.use, report)
    if candidate is None:
        return None
    if recall.outcome is not None:
        return recall.outcome if recall.outcome == candidate.to_dict() else None
    store_recall_outcome(connection, recall.recall_id, candidate.to_dict())
    return candidate.to_dict()
