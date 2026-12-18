"""
Optional query-string filters for the job (assignment), run and result lists.
Each filter applies only when its parameter is sent, so existing callers are unaffected.
Invalid ids are ignored rather than raising errors.
"""
import uuid

OPEN_ASSIGNMENT_STATUSES = ('QUEUED', 'RUNNING')


def _uuid(value):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def apply_job_filters(queryset, request, prefix=''):
    """prefix is the path from the queried model to TestAssignment ('' or 'assignment__' or 'test_run__assignment__')."""
    params = request.query_params
    sample = _uuid(params.get('sample'))
    if params.get('sample') is not None:
        queryset = queryset.filter(**{f'{prefix}specimen__parent_sample_id': sample}) if sample else queryset.none()
    lab = _uuid(params.get('laboratory'))
    if params.get('laboratory') is not None:
        queryset = queryset.filter(**{f'{prefix}work_order__laboratory_id': lab}) if lab else queryset.none()
    if params.get('assigned_to') == 'me':
        queryset = queryset.filter(**{f'{prefix}assigned_technician': request.user})
    if params.get('open') in ('1', 'true'):
        queryset = queryset.filter(**{f'{prefix}status__in': OPEN_ASSIGNMENT_STATUSES})
    return queryset
