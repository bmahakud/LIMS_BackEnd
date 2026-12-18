import base64
from io import BytesIO
import qrcode
from django.db import transaction
from django.core.exceptions import ValidationError
from audit.models import AuditEvent, AuditAction
from .models import (
    Sample, SampleStatus, SampleReceipt, PackagingCondition,
    Specimen, SpecimenStatus, SampleTestChecklist,
)


class SampleLifecycleService:
    """
    Encapsulates atomic state transitions, QR labeling, R-01 checklists,
    and linked retests for the Danieli Corus R-01 Sample Journey.
    """

    ALLOWED_TRANSITIONS = {
        SampleStatus.REGISTERED: [SampleStatus.DISPATCHED, SampleStatus.RECEIVED, SampleStatus.HELD_DAMAGED],
        SampleStatus.DISPATCHED: [SampleStatus.RECEIVED, SampleStatus.HELD_DAMAGED],
        SampleStatus.RECEIVED: [SampleStatus.PREPARATION, SampleStatus.HELD_DAMAGED, SampleStatus.REJECTED],
        SampleStatus.HELD_DAMAGED: [SampleStatus.RECEIVED, SampleStatus.REJECTED],
        SampleStatus.PREPARATION: [SampleStatus.TESTING, SampleStatus.REJECTED],
        SampleStatus.TESTING: [SampleStatus.QA_REVIEW],
        SampleStatus.QA_REVIEW: [SampleStatus.REPORT_ISSUED, SampleStatus.TESTING],
        SampleStatus.REPORT_ISSUED: [SampleStatus.STORED],
        SampleStatus.STORED: [],
        SampleStatus.REJECTED: [],
    }

    @classmethod
    @transaction.atomic
    def record_receipt(
        cls,
        sample: Sample,
        user,
        packaging_condition: str,
        moisture_barrier_intact: bool,
        heat_numbers_verified: bool,
        remarks: str = "",
    ) -> SampleReceipt:
        """
        Processes formal intake receipt. Prevents duplicate receipts and enforces
        valid intake state transitions.
        """
        if SampleReceipt.objects.filter(sample=sample).exists():
            raise ValidationError("Receipt acknowledgement has already been recorded for this sample.")

        if sample.status not in (SampleStatus.REGISTERED, SampleStatus.DISPATCHED, SampleStatus.HELD_DAMAGED):
            raise ValidationError(
                f"Cannot record intake receipt when sample status is '{sample.status}'."
            )

        is_damaged = (
            packaging_condition != PackagingCondition.INTACT
            or not moisture_barrier_intact
        )

        receipt = SampleReceipt.objects.create(
            sample=sample,
            received_by=user,
            packaging_condition=packaging_condition,
            moisture_barrier_intact=moisture_barrier_intact,
            heat_numbers_verified=heat_numbers_verified,
            is_accepted=not is_damaged,
            discrepancy_remarks=remarks,
        )

        sample.status = SampleStatus.HELD_DAMAGED if is_damaged else SampleStatus.RECEIVED
        update_fields = ['status', 'updated_at']
        if not sample.crc_code:
            # Vendor-dispatched samples arrive without a blind CRC lab code; assign it at intake.
            from .codes import next_crc_code
            sample.crc_code = next_crc_code()
            update_fields.append('crc_code')
        sample.save(update_fields=update_fields)

        from projects.vendor_notify import notify_vendor
        notify_vendor(
            sample=sample,
            title=(f"Sample held at intake: {sample.sample_code}" if is_damaged
                   else f"Sample received at lab: {sample.sample_code}"),
            message=("The crate arrived damaged and is on hold. Danieli Corus will contact you."
                     if is_damaged else "Your sample has been received and inspected at the Danieli Corus laboratory."),
        )

        AuditEvent.objects.create(
            actor=user,
            action=AuditAction.RECEIPT,
            entity_type='Sample',
            entity_id=str(sample.id),
            summary=f"Recorded receipt for {sample.sample_code}: {packaging_condition} (status={sample.status}).",
            changes_json={
                'packaging_condition': packaging_condition,
                'moisture_barrier_intact': moisture_barrier_intact,
                'is_accepted': receipt.is_accepted,
                'new_status': sample.status,
            },
        )
        return receipt

    @classmethod
    @transaction.atomic
    def advance_status(cls, sample: Sample, new_status: SampleStatus, actor=None) -> Sample:
        """
        Enforces atomic validation of legal status transitions.
        """
        current = sample.status
        allowed = cls.ALLOWED_TRANSITIONS.get(current, [])
        if new_status not in allowed:
            raise ValidationError(
                f"Illegal state transition: Cannot change sample status from '{current}' to '{new_status}'."
            )

        sample.status = new_status
        sample.save(update_fields=['status', 'updated_at'])

        if actor is not None:
            AuditEvent.objects.create(
                actor=actor,
                action=AuditAction.UPDATE,
                entity_type='Sample',
                entity_id=str(sample.id),
                summary=f"Transitioned sample {sample.sample_code} from {current} to {new_status}.",
                changes_json={'from_status': current, 'to_status': new_status},
            )

        # Phase 2 Event-driven notifications
        try:
            from communications.services import NotificationService
            from communications.models import NotificationEventType
            from accounts.models import RoleType

            if new_status == SampleStatus.QA_REVIEW:
                NotificationService.notify_role(
                    role_type=RoleType.AUTHORIZED_APPROVER,
                    title=f"Sample Awaiting QA Review: {sample.sample_code}",
                    message=f"Sample {sample.sample_code} has advanced to QA review stage. Final decision pending.",
                    event_type=NotificationEventType.PENDING_APPROVAL,
                    facility_id=sample.current_facility_id,
                    sample=sample,
                )
            elif new_status == SampleStatus.HELD_DAMAGED:
                NotificationService.notify_role(
                    role_type=RoleType.LAB_MANAGER,
                    title=f"Intake Hold: Damaged Sample {sample.sample_code}",
                    message=f"Sample {sample.sample_code} flagged as damaged during intake verification.",
                    event_type=NotificationEventType.DEVIATION_ALERT,
                    facility_id=sample.current_facility_id,
                    sample=sample,
                )
        except Exception:
            pass

        return sample

    @classmethod
    @transaction.atomic
    def prepare_child_specimens(
        cls,
        sample: Sample,
        count: int,
        geometry: str,
        dimensions: dict = None,
        actor=None,
    ) -> list[Specimen]:
        """
        Generates child specimens from parent sample maintaining parent-child genealogy.
        """
        if sample.status not in [SampleStatus.RECEIVED, SampleStatus.PREPARATION]:
            raise ValidationError("Specimens can only be prepared after formal receipt acknowledgement.")

        existing_max = sample.specimens.count()
        created_specimens = []

        for i in range(1, count + 1):
            sub_index = existing_max + i
            specimen_code = f"{sample.sample_code}-SP{sub_index:02d}"
            sp = Specimen.objects.create(
                specimen_code=specimen_code,
                parent_sample=sample,
                sub_index=sub_index,
                geometry=geometry,
                length_mm=dimensions.get('length') if dimensions else None,
                width_mm=dimensions.get('width') if dimensions else None,
                height_mm=dimensions.get('height') if dimensions else None,
                planarity_checked=True,
                status=SpecimenStatus.PREPARED,
            )
            created_specimens.append(sp)

        if sample.status != SampleStatus.PREPARATION:
            sample.status = SampleStatus.PREPARATION
            sample.save(update_fields=['status', 'updated_at'])

        if actor is not None:
            AuditEvent.objects.create(
                actor=actor,
                action=AuditAction.PREPARE,
                entity_type='Sample',
                entity_id=str(sample.id),
                summary=f"Prepared {count} specimen(s) ({geometry}) for sample {sample.sample_code}.",
                changes_json={'specimen_codes': [sp.specimen_code for sp in created_specimens]},
            )

        return created_specimens

    @classmethod
    def build_qr_payload(cls, sample: Sample) -> str:
        crc_part = sample.crc_code or ''
        return (
            f"DC-LIMS|SAMPLE:{sample.sample_code}|CRC:{crc_part}"
            f"|LOT:{sample.material_lot.lot_number}|TOKEN:{sample.qr_code_token}"
        )

    @classmethod
    def generate_qr_label_png(cls, sample: Sample) -> bytes:
        """
        Generates a high-contrast PNG QR code image for printing sample labels.
        """
        payload = cls.build_qr_payload(sample)
        qr = qrcode.QRCode(
            version=None,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=8,
            border=2,
        )
        qr.add_data(payload)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buffer = BytesIO()
        img.save(buffer, format="PNG")
        return buffer.getvalue()

    @classmethod
    def generate_qr_label_data(cls, sample: Sample) -> dict:
        png_bytes = cls.generate_qr_label_png(sample)
        return {
            'sample_id': str(sample.id),
            'sample_code': sample.sample_code,
            'crc_code': sample.crc_code,
            'qr_code_token': sample.qr_code_token,
            'lot_number': sample.material_lot.lot_number,
            'material_name': sample.material_lot.material.name,
            'dc_code': sample.material_lot.material.dc_code,
            'project_code': sample.material_lot.project.code,
            'qr_payload': cls.build_qr_payload(sample),
            'qr_png_base64': base64.b64encode(png_bytes).decode('ascii'),
        }

    @classmethod
    @transaction.atomic
    def create_retest_sample(cls, original_sample: Sample, actor, reason: str) -> Sample:
        """
        Creates a linked retest sample (e.g. 87563-RT1) tied to the original sample
        while preserving the original record and report immutably.
        """
        if not reason or len(reason.strip()) < 5:
            raise ValidationError("A clear technical reason is required to initiate a linked retest.")

        retest_index = original_sample.retest_samples.count() + 1
        new_sample_code = f"{original_sample.sample_code}-RT{retest_index}"
        new_crc_code = f"{original_sample.crc_code}-RT{retest_index}" if original_sample.crc_code else None

        retest_sample = Sample.objects.create(
            sample_code=new_sample_code,
            crc_code=new_crc_code,
            material_lot=original_sample.material_lot,
            current_facility=original_sample.current_facility,
            sample_category=original_sample.sample_category,
            status=SampleStatus.RECEIVED,
            quantity_bricks=original_sample.quantity_bricks,
            sampling_date=original_sample.sampling_date,
            sampled_by=original_sample.sampled_by,
            lead_time_days=original_sample.lead_time_days,
            is_counter_sample=False,
            retest_of=original_sample,
            notes=f"Linked Retest #{retest_index} of {original_sample.sample_code}. Reason: {reason.strip()}",
        )

        # Copy existing R-01 checklist if present
        existing_checklist = SampleTestChecklist.objects.filter(sample=original_sample).first()
        if existing_checklist:
            SampleTestChecklist.objects.create(
                sample=retest_sample,
                tests_selected=list(existing_checklist.tests_selected),
                ccs_temp_c=existing_checklist.ccs_temp_c,
                ccs_soaking_hours=existing_checklist.ccs_soaking_hours,
                plc_temp_c=existing_checklist.plc_temp_c,
                plc_soaking_hours=existing_checklist.plc_soaking_hours,
                tc_temperatures_c=list(existing_checklist.tc_temperatures_c),
                chemical_elements=list(existing_checklist.chemical_elements),
                other_tests_description=existing_checklist.other_tests_description,
                testing_standards_followed=existing_checklist.testing_standards_followed,
                remarks=f"Copied from {original_sample.sample_code} for retest.",
                created_by=actor,
            )

        AuditEvent.objects.create(
            actor=actor,
            action=AuditAction.RETEST,
            entity_type='Sample',
            entity_id=str(retest_sample.id),
            summary=f"Created linked retest sample {new_sample_code} from {original_sample.sample_code}.",
            changes_json={
                'original_sample_id': str(original_sample.id),
                'original_sample_code': original_sample.sample_code,
                'retest_sample_code': new_sample_code,
                'reason': reason.strip(),
            },
        )

        # Phase 2 Event-driven notification for retest
        try:
            from communications.services import NotificationService
            from communications.models import NotificationEventType
            from accounts.models import RoleType

            NotificationService.notify_role(
                role_type=RoleType.LAB_MANAGER,
                title=f"Retest Initiated: {new_sample_code}",
                message=f"Retest #{retest_index} created for {original_sample.sample_code}. Reason: {reason.strip()}",
                event_type=NotificationEventType.RETEST_SPAWNED,
                facility_id=original_sample.current_facility_id,
                sample=retest_sample,
            )
        except Exception:
            pass

        return retest_sample
