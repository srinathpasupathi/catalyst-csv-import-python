"""Job function: imports one CSV from Stratus into Data Store."""
import logging
import os
import uuid

import zcatalyst_sdk

from catalyst_store import Source, Store, _call
from errors import StoreError
from importer import DONE, FAILED, MORE, run

logger = logging.getLogger()


def handler(job_request, context):
    try:
        ok = _import(job_request, context)
    except StoreError as err:
        logger.error('import stopped: %s: %s', type(err).__name__, err)
        ok = False
    except Exception as err:  # pylint: disable=broad-except
        # Only the type: an unexpected error can carry headers or a signed URL.
        logger.error('import stopped: unexpected %s', type(err).__name__)
        ok = False
    # A failed job is retried if the job was submitted with retries. The next run resumes.
    if ok:
        context.close_with_success()
    else:
        context.close_with_failure()


def _import(job_request, context):
    # Admin scope: a job has no signed-in user.
    app = zcatalyst_sdk.initialize(req=context, scope='admin')
    bucket = os.environ.get('IMPORT_BUCKET')
    if not bucket or bucket == 'your-bucket-name':
        raise StoreError('Set IMPORT_BUCKET in catalyst-config.json')
    source = Source(app, bucket, job_request.get_job_param('object_key'))
    outcome, state = run(
        Store(app), source, uuid.uuid4().hex,
        remaining_ms=lambda: int(context.get_remaining_execution_time_ms()),
    )
    # There is no report before the end, or if the file was refused before its first row.
    has_report = outcome == DONE or (outcome == FAILED and state.step > 1)
    logger.info('import %s: %s, imported %d, rejected %d, report %s %s', state.import_id, outcome,
                state.imported, state.rejected, source.report_key if has_report else 'none yet' if outcome == MORE else 'none',
                state.message)
    if outcome == MORE:
        _submit_next(app, job_request.get_job_meta_details(), source.key)
    return outcome in (DONE, MORE)


def _submit_next(app, meta, object_key):
    """Submit the same job again, so a long file continues with a fresh time limit."""
    job = {
        'job_name': meta['job_name'],
        'jobpool_id': meta['jobpool_id'],
        'target_type': 'Function',
        'target_id': meta['target_details']['id'],
        'params': {'object_key': object_key},
    }
    config = meta.get('job_config') or {}
    if int(config.get('number_of_retries') or 0) > 0:
        job['job_config'] = config
    _call(app.job_scheduling().job.submit_job, job)
