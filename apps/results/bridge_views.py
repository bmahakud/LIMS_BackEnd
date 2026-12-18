"""
Instrument Bridge endpoints (hardware integration).

The Instrument Bridge is a small program on the lab PC next to a machine (XRF, balance, CCS
press, thermal conductivity, RUL/creep, dilatometer). It reads the machine's export file or
cable output and sends the values here, with that instrument's bridge key in the
`X-Bridge-Key` header. No user login is involved.

The reading goes into the test run that is currently open on that instrument (started on the
Results page or by the technician), and is recorded under that run's technician, exactly as if
it had been entered on the Instrument Feed tab. The audit trail notes that it came from the
bridge and which key sent it.

    GET  /api/v1/results/bridge/status/   -> which run the next reading will go to
    POST /api/v1/results/bridge/ingest/   -> {"kind": "xrf", "specimen_code": "...", "data": {...}}
"""
import hashlib
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from audit.models import AuditAction, AuditEvent
from laboratory.models import InstrumentBridgeKey
from samples.models import SampleStatus
from work_orders.models import AssignmentStatus

from .models import TestRun, TestRunStatus
from .serializers import ResultSerializer
from .services import HardwareAdapterService

KINDS = ('xrf', 'balance', 'ccs', 'thermal', 'rul_creep', 'dilatometer', 'caliper')


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _key_from_request(request):
    raw = (request.headers.get('X-Bridge-Key') or '').strip()
    if not raw:
        return None
    return (
        InstrumentBridgeKey.objects.select_related('instrument')
        .filter(key_hash=hash_key(raw), is_active=True)
        .first()
    )


def _open_run(instrument, specimen_code=None):
    qs = (
        TestRun.objects.select_related('assignment__specimen__parent_sample', 'technician')
        .filter(
            instrument=instrument,
            status=TestRunStatus.RUNNING,
            assignment__status=AssignmentStatus.RUNNING,
        )
        .order_by('-started_at', '-run_number')
    )
    if specimen_code:
        qs = qs.filter(assignment__specimen__specimen_code__iexact=specimen_code.strip())
    return qs.first()


def _run_info(run):
    a = run.assignment
    return {
        'run_id': str(run.id),
        'run_number': run.run_number,
        'specimen_code': a.specimen.specimen_code,
        'sample_code': a.specimen.parent_sample.sample_code,
        'test': a.test_method.test_definition.code,
        'technician': run.technician.get_full_name() or run.technician.email,
        'started_at': run.started_at,
    }


def _dec(data, key, required=True):
    val = data.get(key)
    if val in (None, ''):
        if required:
            raise ValueError(f"'{key}' is required.")
        return None
    try:
        return Decimal(str(val))
    except (InvalidOperation, ValueError):
        raise ValueError(f"'{key}' must be a number, got {val!r}.")


def _ingest(kind, run, data):
    tech = run.technician
    if kind == 'xrf':
        oxides = data.get('oxides')
        if not oxides or not isinstance(oxides, dict):
            raise ValueError("'oxides' must be a dictionary, e.g. {'Al2O3': 71.5}.")
        return HardwareAdapterService.import_xrf_export(run, oxides, tech)
    if kind == 'balance':
        return HardwareAdapterService.ingest_balance_reading(
            test_run=run,
            dry_mass_g=_dec(data, 'dry_mass_g'),
            soaked_mass_g=_dec(data, 'soaked_mass_g'),
            hydrostatic_mass_g=_dec(data, 'hydrostatic_mass_g'),
            water_density=_dec(data, 'water_density_g_cm3', required=False) or Decimal('1.000'),
            technician=tech,
        )
    if kind == 'ccs':
        return HardwareAdapterService.ingest_ccs_machine_data(
            test_run=run, peak_load_kn=_dec(data, 'peak_load_kn'), area_mm2=_dec(data, 'area_mm2'), technician=tech,
            curve=data.get('curve'),
        )
    if kind == 'caliper':
        return HardwareAdapterService.ingest_caliper_length(
            test_run=run, length_mm=_dec(data, 'length_mm'), technician=tech, stage=str(data.get('stage') or ''),
        )
    if kind == 'thermal':
        readings = data.get('readings')
        if not readings or not isinstance(readings, list):
            raise ValueError("'readings' must be a list, e.g. [{'temp_c': 400, 'k_w_mk': 1.45}].")
        return HardwareAdapterService.ingest_thermal_conductivity(run, readings, tech)
    if kind == 'rul_creep':
        values = {k: _dec(data, k, required=False) for k in ('t05_c', 't2_c', 't5_c', 'creep_pct')}
        if all(v is None for v in values.values()):
            raise ValueError("Give at least one of t05_c, t2_c, t5_c, creep_pct.")
        return HardwareAdapterService.ingest_rul_creep(test_run=run, technician=tech, **values)
    if kind == 'dilatometer':
        return HardwareAdapterService.ingest_dilatometer(
            test_run=run, max_temp_c=_dec(data, 'max_temp_c'),
            linear_expansion_pct=_dec(data, 'linear_expansion_pct'), technician=tech,
        )
    raise ValueError(f"Unknown kind {kind!r}. Use one of: {', '.join(KINDS)}.")


class BridgeStatusView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        key = _key_from_request(request)
        if not key:
            return Response({'detail': 'Missing or invalid X-Bridge-Key.'}, status=status.HTTP_401_UNAUTHORIZED)
        inst = key.instrument
        run = _open_run(inst, request.query_params.get('specimen_code'))
        return Response({
            'instrument': {'asset_tag': inst.asset_tag, 'name': inst.name,
                           'calibration_valid': inst.is_calibration_valid},
            'ready': run is not None,
            'run': _run_info(run) if run else None,
            'message': None if run else 'No test is running on this instrument. Start the run on the Results page first.',
        })


class BridgeIngestView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        key = _key_from_request(request)
        if not key:
            return Response({'detail': 'Missing or invalid X-Bridge-Key.'}, status=status.HTTP_401_UNAUTHORIZED)
        inst = key.instrument
        kind = (request.data.get('kind') or '').strip().lower()
        data = request.data.get('data') or {}
        if kind not in KINDS:
            return Response({'detail': f"'kind' must be one of: {', '.join(KINDS)}."}, status=status.HTTP_400_BAD_REQUEST)
        if not isinstance(data, dict):
            return Response({'detail': "'data' must be an object."}, status=status.HTTP_400_BAD_REQUEST)
        if not inst.is_calibration_valid:
            return Response({'detail': f'{inst.asset_tag} is out of calibration or not operational; readings are blocked.'},
                            status=status.HTTP_409_CONFLICT)

        specimen_code = (request.data.get('specimen_code') or '').strip() or None
        run = _open_run(inst, specimen_code)
        if not run:
            where = f' for specimen {specimen_code}' if specimen_code else ''
            return Response({'detail': f'No test is running on {inst.asset_tag}{where}. Start the run on the Results page first.'},
                            status=status.HTTP_409_CONFLICT)
        if run.assignment.specimen.parent_sample.status in (SampleStatus.REPORT_ISSUED, SampleStatus.STORED):
            return Response({'detail': 'Issued or archived sample records cannot be modified.'}, status=status.HTTP_409_CONFLICT)

        info = _run_info(run)
        try:
            with transaction.atomic():
                results = _ingest(kind, run, data)
                AuditEvent.objects.create(
                    actor=run.technician,
                    action=AuditAction.RECORD_RESULT,
                    entity_type='TestRun',
                    entity_id=str(run.id),
                    summary=(f"Instrument Bridge '{key.name}' ({inst.asset_tag}) sent {kind} readings for "
                             f"{info['specimen_code']} run #{run.run_number}: {len(results)} result(s)."),
                    changes_json={'source': 'instrument_bridge', 'bridge_key': key.key_prefix, 'kind': kind},
                )
        except ValueError as e:
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:  # same behaviour as the Instrument Feed endpoints
            return Response({'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)

        key.last_used_at = timezone.now()
        key.save(update_fields=['last_used_at'])
        return Response({'run': info, 'results': ResultSerializer(results, many=True).data}, status=status.HTTP_201_CREATED)
