"""Manual creation acknowledges durable source, independent of index completion."""
from threading import Event

import pytest

from backend.infrastructure.persistence.beancount import ledger_write as journal
from backend.infrastructure.persistence.ledger_projection import LedgerProjectionService


URL = '/api/transactions'
BODY = {'date': '2025-04-01', 'description': 'async-fixture', 'tags': ['proof'], 'postings': [
    {'account': 'Expenses:Food', 'amount': '1.23', 'currency': 'CNY'},
    {'account': 'Assets:Cash', 'amount': '-1.23', 'currency': 'CNY'},
]}


def test_returns_while_worker_is_blocked_then_visible(core_api_client, temp_ledger_env, monkeypatch):
    client = core_api_client
    path = temp_ledger_env['ledger_path']
    entered, release = Event(), Event()
    refresh = LedgerProjectionService.refresh_files

    def delayed(self, *args, **kwargs):
        entered.set()
        assert release.wait(5)
        return refresh(self, *args, **kwargs)

    monkeypatch.setattr(LedgerProjectionService, 'refresh_files', delayed)
    try:
        result = client.post(URL, json=BODY)
        assert result.status_code == 201 and result.headers['X-Projection-State'] == 'pending'
        identifier = result.json()['id']
        assert entered.wait(2)
        assert sum(p.read_text().count(identifier) for p in path.parent.glob('*.beancount')) == 1
        assert client.get(URL + '/projection/status').json()['projection_state'] == 'pending'
        assert client.get(URL).json()['detail']['code'] == 'LEDGER_PROJECTION_PENDING'
        # Fixture router has no production exception handler. No second file write.
        with pytest.raises(journal.LedgerSyncBusy):
            client.post(URL, json={**BODY, 'description': 'must-not-exist'})
    finally:
        release.set()
    with journal.ledger_lock(path):
        assert not journal.has_pending_write(path)
    temp_ledger_env['db_session'].expire_all()
    assert client.get(URL + '/projection/status').json()['projection_state'] == 'ready'
    items = client.get(URL, params={'description': BODY['description']}).json()['items']
    assert [entry['id'] for entry in items] == [identifier]
    assert not any('must-not-exist' in p.read_text() for p in path.parent.glob('*.beancount'))


def test_failed_refresh_preserves_acknowledged_source(core_api_client, temp_ledger_env, monkeypatch):
    path = temp_ledger_env['ledger_path']
    attempted = Event()
    def fail(*args, **kwargs):
        attempted.set()
        raise OSError('simulated database write failure')
    monkeypatch.setattr(LedgerProjectionService, 'refresh_files', fail)
    result = core_api_client.post(URL, json=BODY)
    assert result.status_code == 201 and attempted.wait(3)
    with journal.ledger_lock(path):
        assert journal.deferred_state(path) == 'failed'
    assert core_api_client.get(URL + '/projection/status').json()['projection_state'] == 'failed'
    assert core_api_client.get(URL).status_code == 503
    identifier = result.json()['id']
    assert sum(p.read_text().count(identifier) for p in path.parent.glob('*.beancount')) == 1
    projection = LedgerProjectionService(temp_ledger_env['db_session'], path)
    projection.full_rebuild()
    assert projection.check_consistency()['consistent']


@pytest.mark.parametrize('after_sql', [False, True])
def test_restart_recovers_without_rewriting_source(after_sql, core_api_client, temp_ledger_env, monkeypatch):
    path, session = temp_ledger_env['ledger_path'], temp_ledger_env['db_session']
    # Simulate process loss before worker start, or just after its DB commit but before cleanup.
    def interrupt(path, workspace, manifest, parsed, refresh):
        if after_sql:
            refresh(parsed)
    monkeypatch.setattr(journal, '_start_projection_worker', interrupt)
    response = core_api_client.post(URL, json={**BODY, 'date': '2027-01-01'})
    assert response.status_code == 201
    files = {p: p.read_bytes() for p in path.parent.glob('*.beancount')}
    assert journal.deferred_state(path) == 'pending'
    projection = LedgerProjectionService(session, path)
    projection.full_rebuild()  # same recovery as lifespan
    assert files == {p: p.read_bytes() for p in path.parent.glob('*.beancount')}
    assert not journal.has_pending_write(path)
    assert projection.check_consistency()['consistent']
    items = core_api_client.get(URL, params={'description': BODY['description']}).json()['items']
    assert [item['id'] for item in items] == [response.json()['id']]
