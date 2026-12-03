import json
from dataclasses import dataclass

from core import DomainError, json_text, name, object_value
from playout.execution import TextVoice, play_next
from playout.queue import close_pending_play, enqueue_play, is_queued
from playout.receipts import get_terminal, record_cancellation, record_play, report_is_held
from wire import Use, pending


CONTROL_FIELDS = ('hold_ingress', 'hold_play', 'hold_reply')
RECALL_POLICIES = ('fixed', 'first_played')


@dataclass(frozen=True, slots=True)
class DeviceRequest:
    action: str
    seat: str
    use: Use

    @classmethod
    def parse(cls, body):
        action = name(body.get('action'), 'action')
        if action not in ('send', 'cancel', 'inspect'):
            raise DomainError(400, 'invalid_action', action)
        return cls(action, name(body.get('seat'), 'seat'), Use.parse(body.get('use')))


@dataclass(frozen=True, slots=True)
class DeviceRecall:
    recall_id: str
    edition_id: str
    seat: str
    policy: str
    anchor_request_id: str
    separator_request_ids: tuple
    designated: str | None
    use: Use
    played: bool


def initialize_ingress(connection):
    connection.execute('''
        CREATE TABLE IF NOT EXISTS device_uses (
            request_id TEXT PRIMARY KEY,
            edition_id TEXT NOT NULL,
            seat TEXT NOT NULL,
            code INTEGER NOT NULL,
            payload TEXT NOT NULL,
            UNIQUE (edition_id, seat, code)
        )
    ''')
    connection.execute('''
        CREATE TABLE IF NOT EXISTS incoming_deliveries (
            delivery_id INTEGER PRIMARY KEY AUTOINCREMENT,
            request_id TEXT NOT NULL UNIQUE REFERENCES device_uses (request_id),
            seat TEXT NOT NULL
        )
    ''')
    connection.execute('CREATE INDEX IF NOT EXISTS delivery_order ON incoming_deliveries (seat, delivery_id)')
    connection.execute('''
        CREATE TABLE IF NOT EXISTS device_controls (
            seat TEXT PRIMARY KEY,
            hold_ingress INTEGER NOT NULL DEFAULT 0,
            hold_play INTEGER NOT NULL DEFAULT 0,
            hold_reply INTEGER NOT NULL DEFAULT 0
        )
    ''')
    connection.execute('''
        CREATE TABLE IF NOT EXISTS device_recalls (
            recall_id TEXT PRIMARY KEY,
            edition_id TEXT NOT NULL,
            seat TEXT NOT NULL,
            policy TEXT NOT NULL,
            anchor_request_id TEXT NOT NULL,
            separator_request_ids TEXT NOT NULL,
            designated TEXT,
            use_payload TEXT NOT NULL,
            played INTEGER NOT NULL CHECK (played IN (0, 1))
        )
    ''')


def load_use(connection, request_id):
    row = connection.execute('SELECT payload FROM device_uses WHERE request_id = ?', (request_id,)).fetchone()
    return Use.parse(json.loads(row['payload'])) if row is not None else None


def ensure_seat(seat, seats):
    if seat not in seats:
        raise DomainError(422, 'unknown_seat', f'device does not serve {seat}')


def check_initial_eligibility(connection, request, seats):
    use = request.use
    ensure_seat(request.seat, seats)
    if request.seat != use.seat:
        raise DomainError(422, 'wrong_seat', 'target seat differs from the use')
    existing = load_use(connection, use.request_id)
    if existing is not None:
        if existing != use:
            raise DomainError(409, 'use_conflict', 'original use carries different parameters')
        return True
    slot = connection.execute('''
        SELECT request_id FROM device_uses WHERE edition_id = ? AND seat = ? AND code = ?
    ''', (use.edition_id, use.seat, use.code)).fetchone()
    if slot is not None:
        raise DomainError(409, 'stale_use', 'this edition and seat code already belongs to another use')
    return False


def controls(connection, seat):
    row = connection.execute('SELECT * FROM device_controls WHERE seat = ?', (seat,)).fetchone()
    return {field: bool(row[field]) if row is not None else False for field in CONTROL_FIELDS}


def change_controls(connection, seat, body):
    current = controls(connection, seat)
    for field in CONTROL_FIELDS:
        if field in body:
            if type(body[field]) is not bool:
                raise DomainError(400, 'invalid_input', f'{field} must be boolean')
            current[field] = body[field]
    connection.execute('''
        INSERT INTO device_controls (seat, hold_ingress, hold_play, hold_reply) VALUES (?, ?, ?, ?)
        ON CONFLICT (seat) DO UPDATE SET hold_ingress = excluded.hold_ingress,
            hold_play = excluded.hold_play, hold_reply = excluded.hold_reply
    ''', (seat, *(int(current[field]) for field in CONTROL_FIELDS)))
    return {'seat': seat, **current}


def _device_recall(row):
    return DeviceRecall(
        recall_id=row['recall_id'],
        edition_id=row['edition_id'],
        seat=row['seat'],
        policy=row['policy'],
        anchor_request_id=row['anchor_request_id'],
        separator_request_ids=tuple(json.loads(row['separator_request_ids'])),
        designated=row['designated'],
        use=Use.parse(json.loads(row['use_payload'])),
        played=bool(row['played']),
    )


def get_device_recall(connection, recall_id):
    row = connection.execute(
        'SELECT * FROM device_recalls WHERE recall_id = ?', (recall_id,)
    ).fetchone()
    return _device_recall(row) if row is not None else None


def find_active_device_recall(connection, edition_id, seat):
    row = connection.execute('''
        SELECT * FROM device_recalls WHERE edition_id = ? AND seat = ? AND played = 0
    ''', (edition_id, seat)).fetchone()
    return _device_recall(row) if row is not None else None


def _parse_recall_install(body, seats):
    seat = name(body.get('seat'), 'seat')
    ensure_seat(seat, seats)
    raw = object_value(body.get('recall'), 'recall')
    recall_id = name(raw.get('recall_id'), 'recall_id')
    edition_id = name(raw.get('edition_id'), 'edition_id')
    if name(raw.get('seat'), 'seat') != seat:
        raise DomainError(422, 'wrong_seat', 'target seat differs from the recall')
    policy = raw.get('policy')
    if policy not in RECALL_POLICIES:
        raise DomainError(400, 'invalid_input', 'unknown recall policy')
    anchor = name(raw.get('anchor_request_id'), 'anchor_request_id')
    raw_separators = raw.get('separator_request_ids')
    if not isinstance(raw_separators, list) or len(raw_separators) != 2:
        raise DomainError(400, 'invalid_input', 'separator_request_ids must list two original numbers')
    separators = tuple(name(value, 'separator_request_ids') for value in raw_separators)
    if len(set(separators)) != 2 or anchor in separators:
        raise DomainError(400, 'invalid_input', 'separator numbers must differ from each other and the anchor')
    designated = raw.get('designated')
    if designated is not None:
        designated = name(designated, 'designated')
        if designated not in separators:
            raise DomainError(400, 'invalid_input', 'designated separator must be one of the candidates')
    if policy == 'fixed' and designated is None:
        raise DomainError(400, 'invalid_input', 'fixed policy needs a designated separator')
    if policy == 'first_played' and designated is not None:
        raise DomainError(400, 'invalid_input', 'first_played keeps both separators')
    use = Use.parse(raw.get('use'))
    if (use.request_id, use.edition_id, use.seat) != (recall_id, edition_id, seat):
        raise DomainError(400, 'invalid_input', 'recall use does not match the application')
    return seat, recall_id, edition_id, policy, anchor, separators, designated, use


def handle_recall_install(connection, body, seats):
    seat, recall_id, edition_id, policy, anchor, separators, designated, use = _parse_recall_install(
        body, seats
    )
    existing = get_device_recall(connection, recall_id)
    if existing is not None:
        same = (
            existing.edition_id == edition_id and existing.seat == seat and existing.policy == policy
            and existing.anchor_request_id == anchor and existing.separator_request_ids == separators
            and existing.designated == designated and existing.use == use
        )
        if not same:
            raise DomainError(409, 'recall_conflict', f'{recall_id} already has different parameters')
        return {'status': 'installed', 'recall_id': recall_id}
    if load_use(connection, recall_id) is not None:
        raise DomainError(409, 'recall_conflict', f'{recall_id} is already a normal use')
    taken = connection.execute(
        'SELECT 1 FROM device_recalls WHERE edition_id = ? AND seat = ?', (edition_id, seat)
    ).fetchone()
    if taken is not None:
        raise DomainError(409, 'recall_conflict', f'{seat} already has a recall for {edition_id}')
    slot = connection.execute('''
        SELECT request_id FROM device_uses WHERE edition_id = ? AND seat = ? AND code = ?
    ''', (use.edition_id, use.seat, use.code)).fetchone()
    if slot is not None:
        raise DomainError(409, 'stale_use', 'this edition and seat code already belongs to another use')
    anchor_use = load_use(connection, anchor)
    separator_uses = [load_use(connection, request_id) for request_id in separators]
    for separator_use in separator_uses:
        if separator_use is None:
            continue
        if anchor_use is not None and separator_use.text == anchor_use.text:
            raise DomainError(409, 'recall_ineligible', 'separator text must differ from the anchor')
        if get_terminal(connection, separator_use) is not None:
            raise DomainError(409, 'recall_ineligible', 'a separator is already cancelled or played')
    ready = (
        anchor_use is not None
        and (anchor_use.edition_id, anchor_use.seat) == (edition_id, seat)
        and (get_terminal(connection, anchor_use) or {}).get('status') == 'played'
        and all(
            separator_use is not None
            and (separator_use.edition_id, separator_use.seat) == (edition_id, seat)
            for separator_use in separator_uses
        )
        and all(is_queued(connection, request_id) for request_id in separators)
    )
    if not ready:
        return {'status': 'pending', 'recall_id': recall_id}
    connection.execute('''
        INSERT INTO device_uses (request_id, edition_id, seat, code, payload) VALUES (?, ?, ?, ?, ?)
    ''', (use.request_id, use.edition_id, use.seat, use.code, json_text(use.to_dict())))
    connection.execute('''
        INSERT INTO device_recalls (recall_id, edition_id, seat, policy, anchor_request_id,
                                    separator_request_ids, designated, use_payload, played)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
    ''', (
        recall_id, edition_id, seat, policy, anchor, json_text(list(separators)), designated,
        json_text(use.to_dict()),
    ))
    return {'status': 'installed', 'recall_id': recall_id}


def ensure_cancellation_allowed(connection, use):
    recall = find_active_device_recall(connection, use.edition_id, use.seat)
    if recall is None or use.request_id not in recall.separator_request_ids:
        return
    if recall.policy == 'fixed':
        if use.request_id == recall.designated:
            raise DomainError(409, 'separator_protected', f'{use.request_id} is the designated separator')
        return
    other_id = next(item for item in recall.separator_request_ids if item != use.request_id)
    other_use = load_use(connection, other_id)
    if other_use is None or get_terminal(connection, other_use) is not None:
        raise DomainError(409, 'separator_protected', f'{use.request_id} is the last qualified separator')


def maybe_play_recall(connection, use, sequence, hold_reply):
    recall = find_active_device_recall(connection, use.edition_id, use.seat)
    if recall is None:
        return None
    if recall.policy == 'fixed':
        if use.request_id != recall.designated:
            return None
    elif use.request_id not in recall.separator_request_ids:
        return None
    anchor = connection.execute(
        'SELECT sequence FROM voice_events WHERE seat = ? AND request_id = ?',
        (use.seat, recall.anchor_request_id),
    ).fetchone()
    if anchor is None or anchor['sequence'] >= sequence:
        return None
    recall_sequence = TextVoice(connection).emit(recall.use)
    record_play(connection, recall.use, recall_sequence, hold_reply)
    connection.execute(
        'UPDATE device_recalls SET played = 1 WHERE recall_id = ?', (recall.recall_id,)
    )
    return get_terminal(connection, recall.use)


def _deliver(connection, seat, selected_request):
    statement = 'SELECT delivery_id, request_id FROM incoming_deliveries WHERE seat = ?'
    parameters = [seat]
    if selected_request is not None:
        statement += ' AND request_id = ?'
        parameters.append(selected_request)
    rows = connection.execute(statement + ' ORDER BY delivery_id', parameters).fetchall()
    for row in rows:
        use = load_use(connection, row['request_id'])
        if use is None or use.seat != seat:
            raise RuntimeError('incoming delivery lost its original use')
        if get_terminal(connection, use) is None:
            enqueue_play(connection, use)
        connection.execute('DELETE FROM incoming_deliveries WHERE delivery_id = ?', (row['delivery_id'],))
    return [row['request_id'] for row in rows]


def advance_queue(connection, seat, selected_request=None):
    options = controls(connection, seat)
    delivered = []
    if selected_request is not None or not options['hold_ingress']:
        delivered = _deliver(connection, seat, selected_request)
    played = []
    if not options['hold_play']:
        while True:
            outcome = play_next(connection, seat, load_use, options['hold_reply'])
            if outcome is None:
                break
            if outcome['status'] == 'played':
                played.append(outcome['receipt'])
                follow_up = maybe_play_recall(
                    connection, Use.parse(outcome['use']), outcome['receipt']['sequence'],
                    options['hold_reply'],
                )
                if follow_up is not None and follow_up['status'] == 'played':
                    played.append(follow_up['receipt'])
    return {'delivered': delivered, 'played': played}


def handle_device_request(connection, request, seats):
    use = request.use
    existing = check_initial_eligibility(connection, request, seats)
    if existing:
        terminal = get_terminal(connection, use)
        if terminal is not None:
            return terminal
    if request.action == 'inspect':
        return pending()
    if get_device_recall(connection, use.request_id) is not None:
        raise DomainError(409, 'recall_use', 'recall numbers only play through their recall')
    if not existing:
        connection.execute('''
            INSERT INTO device_uses (request_id, edition_id, seat, code, payload) VALUES (?, ?, ?, ?, ?)
        ''', (use.request_id, use.edition_id, use.seat, use.code, json_text(use.to_dict())))
    if request.action == 'cancel':
        ensure_cancellation_allowed(connection, use)
        outcome = record_cancellation(connection, use)
        close_pending_play(connection, use.request_id)
        return outcome
    connection.execute('''
        INSERT INTO incoming_deliveries (request_id, seat) VALUES (?, ?)
        ON CONFLICT (request_id) DO NOTHING
    ''', (use.request_id, use.seat))
    advance_queue(connection, use.seat)
    terminal = get_terminal(connection, use)
    if terminal is None or report_is_held(connection, use.request_id):
        return pending()
    return terminal
