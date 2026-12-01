"""Measure manual creation latency and visibility on an isolated synthetic ledger."""
import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from benchmark_transaction_save import (
    compare_projection, configure_isolation, distribution, generate_ledger, positive_int, working_directory,
)


def measure(size, iterations):
    with TemporaryDirectory(prefix='beanmind-projection-ab-') as tmp, working_directory(Path(tmp)):
        root = Path(tmp)
        configure_isolation(root)
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from fastapi.testclient import TestClient
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session
        from backend.config import settings
        from backend.config.dependencies import engine
        from backend.infrastructure.persistence.db.models import Base
        from backend.infrastructure.persistence.ledger_projection import LedgerProjectionService
        from backend.main import app

        generate_ledger(settings.LEDGER_FILE, size, 'explicit', 'auto_accounts')
        post_ms, visible_ms, cross_ms, burst = [], [], [], []
        url = '/api/transactions'
        with TestClient(app) as client:
            def post(label, year=2025):
                start = monotonic()
                res = client.post(url, json={'description': label, 'date': f'{year}-04-01', 'tags': ['saved'],
                    'postings': [{'account': 'Expenses:Food', 'amount': '1.23', 'currency': 'CNY'},
                                 {'account': 'Assets:Cash', 'amount': '-1.23', 'currency': 'CNY'}]})
                ack = monotonic()
                if res.status_code != 201 or res.headers.get('X-Projection-State') != 'pending':
                    raise RuntimeError(f'unexpected acknowledgement: HTTP {res.status_code}')
                return (ack - start) * 1000, ack, res.json()['id']

            def visible(label, result):
                _, ack, identifier = result
                while monotonic() - ack < 30:
                    page = client.get(url, params={'description': label})
                    if page.status_code == 200 and any(item['id'] == identifier for item in page.json()['items']):
                        return (monotonic() - ack) * 1000
                    if page.status_code not in {200, 503}:
                        raise RuntimeError(f'unexpected list HTTP {page.status_code}')
                    sleep(.01)
                raise RuntimeError('acknowledged transaction not visible')

            visible('warm', post('warm'))
            for i in range(iterations):
                label = f'isolated-{i}'
                result = post(label)
                post_ms.append(result[0])
                visible_ms.append(visible(label, result))
            for i in range(iterations):
                label = f'new-year-{i}'
                result = post(label, 2026 + i)
                cross_ms.append(result[0])
                visible(label, result)
            start = monotonic()
            for i in range(iterations):
                label = f'burst-{i}'
                result = post(label)
                burst.append(result[0])
            visible(label, result)
            burst_total = round((monotonic() - start) * 1000, 2)
        expected = create_engine(f'sqlite:///{root / "rebuilt.db"}')
        try:
            Base.metadata.create_all(expected)
            with Session(expected) as db:
                LedgerProjectionService(db, settings.LEDGER_FILE).rebuild_all()
            consistency = compare_projection(engine, expected)
        finally:
            expected.dispose()
            engine.dispose()
        return {'size': size, 'iterations': iterations, 'post_ms': distribution(post_ms),
                'visible_after_ack_ms': distribution(visible_ms), 'new_year_post_ms': distribution(cross_ms),
                'burst_post_ms': distribution(burst), 'burst_to_visible_ms': burst_total, 'consistency': consistency}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--size', type=positive_int, required=True)
    parser.add_argument('--iterations', type=positive_int, default=20)
    args = parser.parse_args()
    print(json.dumps(measure(args.size, args.iterations)))
