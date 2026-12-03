from core import DomainError, StatusReply, name, object_value, transaction
from dispatch.allocation import reserve_code
from dispatch.device_client import DeviceUnavailable
from dispatch.recall_store import (
    Recall, find_active_recall, get_recall, insert_recall, mark_installed, mark_refused,
)
from dispatch.requests import get_request
from dispatch.results import get_outcome
from lesson.edition import get_edition
from wire import Use

POLICIES = ('fixed', 'first_played')


def parse_application(body):
    object_value(body, 'body')
    recall_id = name(body.get('recall_id'), 'recall_id')
    edition_id = name(body.get('edition_id'), 'edition_id')
    seat = name(body.get('seat'), 'seat')
    anchor = name(body.get('anchor_request_id'), 'anchor_request_id')
    raw_separators = body.get('separator_request_ids')
    if not isinstance(raw_separators, list) or len(raw_separators) != 2:
        raise DomainError(400, 'invalid_input', 'separator_request_ids must list two original numbers')
    separators = tuple(name(value, 'separator_request_ids') for value in raw_separators)
    if len(set(separators)) != 2 or anchor in separators:
        raise DomainError(400, 'invalid_input', 'separator numbers must differ from each other and the anchor')
    policy = body.get('policy')
    if policy is not None and policy not in POLICIES:
        raise DomainError(400, 'invalid_input', f'policy must be one of {POLICIES}')
    designated = body.get('separator_request_id')
    if designated is not None:
        designated = name(designated, 'separator_request_id')
        if designated not in separators:
            raise DomainError(400, 'invalid_input', 'designated separator must be one of the candidates')
        if policy == 'first_played':
            raise DomainError(400, 'invalid_input', 'first_played keeps both separators')
        policy = 'fixed'
    elif policy is None:
        policy = 'first_played'
    elif policy == 'fixed':
        raise DomainError(400, 'invalid_input', 'fixed policy needs a designated separator_request_id')
    return recall_id, edition_id, seat, anchor, separators, policy, designated


def _played_receipt(connection, request_id):
    outcome = get_outcome(connection, request_id)
    if outcome is not None and outcome.status == 'played':
        return outcome.receipt
    return None


def determine_separator(connection, recall):
    if recall.policy == 'fixed':
        if not recall.installed:
            return None, None
        return recall.designated, _played_receipt(connection, recall.designated)
    recall_receipt = (recall.outcome or {}).get('receipt')
    if recall_receipt is None:
        return None, None
    for candidate in recall.separator_request_ids:
        receipt = _played_receipt(connection, candidate)
        if receipt is not None and receipt['sequence'] < recall_receipt['sequence']:
            return candidate, receipt
    return None, None


def recall_view(connection, recall):
    anchor_receipt = _played_receipt(connection, recall.anchor_request_id)
    separator_id, separator_receipt = determine_separator(connection, recall)
    recall_receipt = (recall.outcome or {}).get('receipt')
    body = {
        'recall_id': recall.recall_id,
        'edition_id': recall.edition_id,
        'seat': recall.seat,
        'anchor_request_id': recall.anchor_request_id,
        'separator_request_ids': list(recall.separator_request_ids),
        'policy': recall.policy,
        'installed': recall.installed,
        'status': 'played' if recall_receipt is not None else 'pending',
        'separator_request_id': separator_id,
        'receipts': {
            'anchor': anchor_receipt,
            'separator': separator_receipt,
            'recall': recall_receipt,
        },
    }
    verified = anchor_receipt is not None and separator_receipt is not None and recall_receipt is not None
    return StatusReply(200 if verified else 202, body)


def recall_query(connection, recall_id):
    recall = get_recall(connection, recall_id)
    if recall is None:
        raise DomainError(404, 'recall_not_found', f'no spaced recall {recall_id}')
    if recall.refused:
        raise DomainError(409, 'recall_ineligible', f'{recall_id} was refused')
    return recall_view(connection, recall)


def recall_summary(connection, recall):
    separator_id, separator_receipt = determine_separator(connection, recall)
    return {
        'recall_id': recall.recall_id,
        'seat': recall.seat,
        'policy': recall.policy,
        'separator_request_id': separator_id,
        'receipts': {
            'anchor': _played_receipt(connection, recall.anchor_request_id),
            'separator': separator_receipt,
            'recall': (recall.outcome or {}).get('receipt'),
        },
    }


def _require_normal_requests(connection, application):
    _, edition_id, seat, anchor, separators, _, _ = application
    get_edition(connection, edition_id)
    uses = []
    for request_id in (anchor, *separators):
        request = get_request(connection, request_id)
        if request is None:
            raise DomainError(404, 'exercise_not_found', f'no exercise {request_id}')
        if request.use.edition_id != edition_id or request.use.seat != seat:
            raise DomainError(409, 'recall_ineligible', f'{request_id} belongs to another edition or seat')
        uses.append(request.use)
    return uses


def _check_eligibility(connection, application):
    _, _, _, anchor, _, _, _ = application
    anchor_use, *separator_uses = _require_normal_requests(connection, application)
    anchor_outcome = get_outcome(connection, anchor)
    if anchor_outcome is not None and anchor_outcome.status == 'cancelled':
        raise DomainError(409, 'recall_ineligible', f'anchor {anchor} is cancelled')
    for use in separator_uses:
        if use.text == anchor_use.text:
            raise DomainError(409, 'recall_ineligible', 'separator text must differ from the anchor')
        if get_outcome(connection, use.request_id) is not None:
            raise DomainError(409, 'recall_ineligible', f'separator {use.request_id} is already settled')


def _recheck_pending(connection, recall):
    if recall.installed:
        return
    anchor_outcome = get_outcome(connection, recall.anchor_request_id)
    if anchor_outcome is not None and anchor_outcome.status == 'cancelled':
        raise DomainError(409, 'recall_ineligible', f'anchor {recall.anchor_request_id} is cancelled')


def _build_use(connection, application):
    recall_id, edition_id, seat, anchor, _, _, _ = application
    anchor_use = get_request(connection, anchor).use
    return Use(
        recall_id, edition_id, seat, reserve_code(connection, edition_id, seat),
        anchor_use.phrase_id, anchor_use.language, anchor_use.segment,
        anchor_use.position, anchor_use.text,
    )


def _accept(connection, application):
    recall_id, edition_id, seat, anchor, separators, policy, designated = application
    existing = get_recall(connection, recall_id)
    if existing is not None:
        if existing.selection != (edition_id, seat, anchor, separators, policy, designated):
            raise DomainError(409, 'recall_conflict', f'{recall_id} already has different parameters')
        return existing
    if get_request(connection, recall_id) is not None:
        raise DomainError(409, 'recall_conflict', f'{recall_id} is already an exercise number')
    _check_eligibility(connection, application)
    if find_active_recall(connection, edition_id, seat) is not None:
        raise DomainError(409, 'recall_conflict', f'{seat} already has a recall for {edition_id}')
    use = _build_use(connection, application)
    recall = Recall(
        recall_id, edition_id, seat, use.code, policy, anchor, separators, designated,
        use, installed=False, refused=False, outcome=None,
    )
    insert_recall(connection, recall)
    return recall


def _store_refusal(connection, application):
    recall_id, edition_id, seat, anchor, separators, policy, designated = application
    use = _build_use(connection, application)
    insert_recall(connection, Recall(
        recall_id, edition_id, seat, use.code, policy, anchor, separators, designated,
        use, installed=False, refused=True, outcome=None,
    ))


def _accept_application(connection, application):
    with transaction(connection):
        refusal = None
        try:
            recall = _accept(connection, application)
        except DomainError as exc:
            refusal = exc
            if exc.status == 409 and exc.code == 'recall_ineligible':
                _store_refusal(connection, application)
        if refusal is None:
            if recall.refused:
                refusal = DomainError(409, 'recall_ineligible', f'{recall.recall_id} was refused')
            else:
                try:
                    _recheck_pending(connection, recall)
                except DomainError as exc:
                    mark_refused(connection, recall.recall_id)
                    refusal = exc
    return refusal


def _install_payload(recall):
    return {
        'recall_id': recall.recall_id,
        'edition_id': recall.edition_id,
        'seat': recall.seat,
        'policy': recall.policy,
        'anchor_request_id': recall.anchor_request_id,
        'separator_request_ids': list(recall.separator_request_ids),
        'designated': recall.designated,
        'use': recall.use.to_dict(),
    }


def submit_spaced_recall(connection, client, body):
    application = parse_application(body)
    refusal = _accept_application(connection, application)
    if refusal is not None:
        raise refusal
    with transaction(connection):
        recall = get_recall(connection, application[0])
        if not recall.installed and _played_receipt(connection, recall.anchor_request_id) is not None:
            payload = _install_payload(recall)
        else:
            payload = None
    reply = None
    if payload is not None:
        try:
            reply = client.install_recall(payload)
        except DeviceUnavailable:
            reply = None
        except DomainError as exc:
            if exc.status == 409:
                with transaction(connection):
                    mark_refused(connection, application[0])
            raise
    with transaction(connection):
        if reply is not None and reply.get('status') == 'installed':
            mark_installed(connection, application[0])
        return recall_view(connection, get_recall(connection, application[0]))
