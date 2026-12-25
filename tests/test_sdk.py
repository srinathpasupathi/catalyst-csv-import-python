"""Checks the installed SDK against a local server, because this project depends on what it does."""
import json
import threading
from http.server import BaseHTTPRequestHandler
from socketserver import TCPServer

import pytest
import zcatalyst_sdk
from zcatalyst_sdk import _http_client

from catalyst_store import Source, Store, _call
from errors import Duplicate, Unavailable


class Request:
    headers = {
        'X-ZC-ProjectId': '1', 'X-ZC-Project-Key': '1', 'X-ZC-Project-Domain': 'http://localhost',
        'X-ZC-Environment': 'Development', 'x-zc-admin-cred-type': 'token', 'x-zc-admin-cred-token': 'fake',
        'x-zc-user-cred-type': 'token', 'x-zc-user-cred-token': 'fake', 'x-zc-user-type': 'admin',
    }


@pytest.fixture
def server(monkeypatch):
    seen, answers = [], []

    class Handler(BaseHTTPRequestHandler):
        def _any(self):
            body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
            seen.append((self.command, self.path, dict(self.headers), body))
            answer = answers.pop(0) if answers else (200, {'status': 'success', 'data': []})
            if answer is None:
                self.close_connection = True  # Received, but never answered
                return
            status, data = answer
            data = data if isinstance(data, bytes) else json.dumps(data).encode()
            self.send_response(status)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        do_GET = do_POST = do_PUT = _any

        def log_message(self, *args):
            pass

    httpd = TCPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=lambda: httpd.serve_forever(0.01), daemon=True).start()
    url = f'http://127.0.0.1:{httpd.server_address[1]}'
    monkeypatch.setattr(_http_client, 'APP_DOMAIN', url)
    yield url, seen, answers
    httpd.shutdown()
    httpd.server_close()


def app():
    return zcatalyst_sdk.initialize(req=Request(), scope='admin')


def test_an_insert_without_an_answer_is_sent_once_and_reported_as_unavailable(server):
    _, seen, answers = server
    answers.append(None)
    with pytest.raises(Unavailable):
        Store(app()).insert_customers([{'customer_id': 'C1'}])
    assert len(seen) == 1


def test_a_read_without_an_answer_is_sent_again(server):
    _, seen, answers = server
    answers += [None, (200, {'data': {'size': 3, 'etag': 'x'}})]
    assert Source(app(), 'bucket', 'a.csv').size == 3
    assert len(seen) == 2


def test_duplicate_error(server):
    _, _, answers = server
    answers.append((409, {'status': 'failure', 'data': {'error_code': 'DUPLICATE_VALUE', 'message': 'x'}}))
    with pytest.raises(Duplicate):
        Store(app()).insert_customers([{'customer_id': 'C1'}])


def test_range_download_and_upload_headers(server):
    url, seen, answers = server
    details = (200, {'data': {'size': '10', 'etag': 'x'}})
    signature = (200, {'data': {'signature': 'stsSignature=s', 'expiry_time': 9999999999999}})
    answers += [details, signature, (206, b'cde'), details, (200, b'')]
    source = Source(app(), 'range-test', 'a.csv')
    source._bucket.bucket_domain = url
    assert source.read(2, 5) == b'cde'
    assert seen[2][2]['Range'] == 'bytes=2-4'
    source.write_part(1, 'run1', b'')
    assert seen[4][0] == 'PUT'
    assert seen[4][2]['overwrite'] == 'true'
    assert seen[4][3] == b'\n'


def test_job_submission_uses_the_current_property(server):
    _, seen, _ = server
    _call(app().job_scheduling().job.submit_job, {'job_name': 'x'})
    assert seen[0][1].endswith('/job_scheduling/job')
    assert json.loads(seen[0][3])['source_type'] == 'API'
