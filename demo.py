import json

from lab import ClassroomLab, load_example
from recall_fixture import RecallLab, prepare


def run_workday(lab, example):
    proofs = [lab.register(phrase)['proof'] for phrase in example['materials']]
    frozen = lab.freeze(example['first_edition'])
    rejected = lab.teacher('/freeze', {
        'edition_id': 'rejected', 'seats': {'A': ['M1'], 'B': ['absent']},
    }, expect=422)

    lab.control('A', hold_reply=True)
    delayed = lab.send('A-north', 'M2')
    lab.control('A', hold_reply=False)
    morning = lab.send('A-morning', 'M1')

    lab.control('B', hold_play=True)
    queued = lab.send('B-seat', 'C1', seat='B')
    stopped = lab.cancel('B-seat')
    lab.control('B', hold_play=False)
    lab.step('B')
    blocked = lab.seal()
    missing_record = lab.read(expect=404)
    held_lookup = lab.lookup('A-north')

    lab.restart()
    lab.device('/release-report', {'request_id': 'A-north'})
    collection = lab.teacher('/collect', {})
    north = lab.lookup('A-north')
    record = lab.seal()
    events = lab.events()

    lab.register(example['later_material'])
    later = lab.freeze(example['later_edition'])
    lab.restart()
    reread = lab.read()
    return {
        'proofs': proofs, 'frozen': frozen, 'rejected': rejected,
        'delayed': delayed, 'morning': morning, 'queued': queued, 'stopped': stopped,
        'blocked': blocked, 'missing_record': missing_record, 'held_lookup': held_lookup,
        'collection': collection, 'north': north, 'record': record, 'events': events,
        'later': later, 'reread': reread,
    }


def run_recall(example):
    with RecallLab(example['seats']) as lab:
        application = prepare(lab, example)
        applied = lab.teacher('/spaced-recalls', application, expect=202)
        stopped = lab.cancel('B')
        protected = lab.teacher('/cancel', {'request_id': 'C'}, expect=409)
        lab.stop_teacher()
        lab.control('A', hold_play=False, hold_reply=True)
        lab.step('A')
        events = lab.events('A')
        lab.start_teacher()
        waiting = lab.teacher('/spaced-recalls', query={'recall_id': 'RPT'}, expect=202)
        blocked = lab.seal()
        lab.device('/release-report', {'request_id': 'C'})
        lab.device('/release-report', {'request_id': 'RPT'})
        collection = lab.teacher('/collect', {})
        view = lab.teacher('/spaced-recalls', query={'recall_id': 'RPT'})
        record = lab.seal()
        reread = lab.read()
        return {
            'application': applied, 'stopped': stopped, 'protected': protected,
            'events': events, 'waiting': waiting, 'blocked': blocked,
            'collection': collection, 'view': view, 'record': record, 'reread': reread,
        }


def main():
    example = load_example()
    with ClassroomLab(example['seats']) as lab:
        result = run_workday(lab, example)
    print(json.dumps({'workday': result, 'spaced_recall': run_recall(example)},
                     ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
