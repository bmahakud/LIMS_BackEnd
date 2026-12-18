import threading
from datetime import date

import pytest
from django.db import connection
from django.utils import timezone
from rest_framework.test import APIClient

from samples.models import Sample
from samples.serializers import SampleCreateSerializer
from tests.test_phase2_comprehensive import phase2_test_env  # noqa: F401  (fixture)

URL = '/api/v1/samples/samples/'


def _payload(env, **extra):
    data = {
        'material_lot': str(env['lot'].id), 'current_facility': str(env['facility'].id),
        'sample_category': 'BRICKS', 'quantity_bricks': 5,
        'sampling_date': '2026-03-01', 'sampled_by': 'DC Site Inspector',
    }
    data.update(extra)
    return data


@pytest.fixture
def clerk_client(phase2_test_env):
    client = APIClient()
    client.force_authenticate(user=phase2_test_env['clerk'])
    return client


@pytest.mark.django_db
def test_blank_codes_are_generated_sequentially(phase2_test_env, clerk_client):
    env = phase2_test_env
    year = timezone.localdate().year
    first = clerk_client.post(URL, _payload(env, sample_code='', crc_code=''), format='json')
    second = clerk_client.post(URL, _payload(env, sample_code='', crc_code=''), format='json')
    assert first.status_code == 201 and second.status_code == 201, (first.content, second.content)
    assert first.json()['sample_code'] == f'DC-SMP-{year}-0001'
    assert second.json()['sample_code'] == f'DC-SMP-{year}-0002'
    assert first.json()['crc_code'] == '87500'
    assert second.json()['crc_code'] == '87501'


@pytest.mark.django_db
def test_crc_continues_after_highest_existing_number(phase2_test_env, clerk_client):
    env = phase2_test_env
    assert clerk_client.post(URL, _payload(env, sample_code='PALLET-A', crc_code='87563'), format='json').status_code == 201
    res = clerk_client.post(URL, _payload(env, sample_code='', crc_code=''), format='json')
    assert res.json()['crc_code'] == '87564'


@pytest.mark.django_db
def test_typed_codes_are_kept_and_duplicates_rejected(phase2_test_env, clerk_client):
    env = phase2_test_env
    ok = clerk_client.post(URL, _payload(env, sample_code='Lot 10 kka/01', crc_code='87600'), format='json')
    assert ok.status_code == 201 and ok.json()['sample_code'] == 'Lot 10 kka/01'

    dup_sample = clerk_client.post(URL, _payload(env, sample_code='Lot 10 kka/01', crc_code=''), format='json')
    assert dup_sample.status_code == 400 and 'sample_code' in dup_sample.json()

    dup_crc = clerk_client.post(URL, _payload(env, sample_code='', crc_code='87600'), format='json')
    assert dup_crc.status_code == 400 and 'crc_code' in dup_crc.json()


@pytest.mark.django_db
def test_generator_skips_manually_typed_sequence_numbers(phase2_test_env, clerk_client):
    env = phase2_test_env
    year = timezone.localdate().year
    clerk_client.post(URL, _payload(env, sample_code=f'DC-SMP-{year}-0007'), format='json')
    res = clerk_client.post(URL, _payload(env, sample_code=''), format='json')
    assert res.json()['sample_code'] == f'DC-SMP-{year}-0008'


@pytest.mark.django_db
def test_api_clients_without_crc_field_keep_previous_behaviour(phase2_test_env, clerk_client):
    env = phase2_test_env
    omitted = clerk_client.post(URL, _payload(env, sample_code='PALLET-B'), format='json')
    explicit_null = clerk_client.post(URL, _payload(env, sample_code='PALLET-C', crc_code=None), format='json')
    assert omitted.status_code == 201 and omitted.json()['crc_code'] is None
    assert explicit_null.status_code == 201 and explicit_null.json()['crc_code'] is None


@pytest.mark.django_db(transaction=True)
def test_simultaneous_registrations_never_share_a_code(phase2_test_env):
    env = phase2_test_env
    data = {
        'material_lot': env['lot'].id, 'current_facility': env['facility'].id,
        'sample_category': 'BRICKS', 'quantity_bricks': 5,
        'sampling_date': date(2026, 3, 1), 'sampled_by': 'DC Site Inspector',
        'sample_code': '', 'crc_code': '',
    }
    errors = []
    barrier = threading.Barrier(8)

    def register():
        try:
            barrier.wait()
            serializer = SampleCreateSerializer(data=data)
            serializer.is_valid(raise_exception=True)
            serializer.save()
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(repr(exc))
        finally:
            connection.close()

    threads = [threading.Thread(target=register) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, errors
    codes = list(Sample.objects.values_list('sample_code', 'crc_code'))
    assert len(codes) == 8
    assert len({c[0] for c in codes}) == 8 and len({c[1] for c in codes}) == 8
