from decimal import Decimal
from typing import List, Optional, Tuple
from django.db.models import Q
from .models import SpecificationEvaluationStatus, QAReview
from test_catalogue.models import SpecificationLimit, SpecificationSet
from results.models import Result, ComparisonQualifier
from samples.models import Sample


class SpecificationService:
    """
    Evaluates Results against approved SpecificationLimits.
    Correctly handles <, <=, >, >=, ~, dual min/max ranges, signed quantities (PLC),
    missing data, and qualified strings without silently passing ambiguous readings.
    """

    @classmethod
    def evaluate_result(cls, result: Result, limit: SpecificationLimit) -> Tuple[SpecificationEvaluationStatus, Optional[Decimal], str]:
        if result.numeric_value is None and not result.raw_input_text:
            return SpecificationEvaluationStatus.MISSING_DATA, None, "No result data recorded."

        val = result.numeric_value
        qual = result.qualifier
        min_v = limit.min_value
        max_v = limit.max_value

        if val is None:
            return SpecificationEvaluationStatus.NEEDS_REVIEW, None, f"Unparsed observation '{result.raw_input_text}' requires technical review."

        if qual == ComparisonQualifier.APPROX:
            return SpecificationEvaluationStatus.NEEDS_REVIEW, None, f"Approximate value '{result.raw_input_text}' requires technical review."

        # Greater-than / Greater-than-or-equal qualified readings (e.g. RUL '>1600')
        if qual in (ComparisonQualifier.GREATER_THAN, ComparisonQualifier.GREATER_THAN_OR_EQUAL):
            # If an upper bound exists, an unbounded upper value can either definitively fail or be indeterminate
            if max_v is not None:
                exceeds = (val >= max_v) if qual == ComparisonQualifier.GREATER_THAN else (val > max_v)
                if exceeds:
                    return SpecificationEvaluationStatus.FAIL, val - max_v, f"Value {result.raw_input_text} exceeds maximum allowable {max_v}."
                return SpecificationEvaluationStatus.INDETERMINATE, None, f"Qualified value {result.raw_input_text} cannot confirm compliance with upper limit {max_v}."

            if min_v is not None:
                if val >= min_v:
                    return SpecificationEvaluationStatus.PASS, val - min_v, f"Value {result.raw_input_text} satisfies minimum requirement >= {min_v}."
                return SpecificationEvaluationStatus.INDETERMINATE, None, f"Qualified value {result.raw_input_text} cannot establish definitive compliance with minimum {min_v}."

            return SpecificationEvaluationStatus.NEEDS_REVIEW, None, "Specification limit has neither min nor max bound."

        # Less-than / Less-than-or-equal qualified readings (e.g. Na2O '<0.05')
        if qual in (ComparisonQualifier.LESS_THAN, ComparisonQualifier.LESS_THAN_OR_EQUAL):
            # If a lower bound exists, an unbounded lower value can either definitively fail or be indeterminate
            if min_v is not None:
                below = (val <= min_v) if qual == ComparisonQualifier.LESS_THAN else (val < min_v)
                if below:
                    return SpecificationEvaluationStatus.FAIL, min_v - val, f"Value {result.raw_input_text} fails minimum requirement {min_v}."
                return SpecificationEvaluationStatus.INDETERMINATE, None, f"Qualified value {result.raw_input_text} cannot confirm compliance with lower limit {min_v}."

            if max_v is not None:
                if val <= max_v:
                    return SpecificationEvaluationStatus.PASS, max_v - val, f"Value {result.raw_input_text} satisfies maximum requirement <= {max_v}."
                return SpecificationEvaluationStatus.INDETERMINATE, None, f"Qualified value {result.raw_input_text} cannot establish definitive compliance with maximum {max_v}."

            return SpecificationEvaluationStatus.NEEDS_REVIEW, None, "Specification limit has neither min nor max bound."

        # Exact numeric range checking (handles signed quantities like PLC -0.20% to +0.20%)
        if min_v is not None and val < min_v:
            delta = min_v - val
            return SpecificationEvaluationStatus.DEVIATION, -delta, f"Value {val} {result.unit} falls below required minimum {min_v} {limit.unit}."

        if max_v is not None and val > max_v:
            delta = val - max_v
            return SpecificationEvaluationStatus.DEVIATION, delta, f"Value {val} {result.unit} exceeds allowable maximum {max_v} {limit.unit}."

        return SpecificationEvaluationStatus.PASS, Decimal('0.0'), f"Value {val} {result.unit} conforms to specification limits."

    @classmethod
    def find_matching_limit(cls, result: Result, spec_set: SpecificationSet, sample: Sample) -> Optional[SpecificationLimit]:
        material = sample.material_lot.material
        base_qs = SpecificationLimit.objects.filter(
            specification_set=spec_set
        ).filter(
            Q(material=material) | Q(material_grade__iexact=material.name)
        )
        # 1. Exact match by parameter_code (handles chemical oxides Al2O3/SiO2 & RUL T0.5/T2/T5)
        limit = base_qs.filter(parameter_code__iexact=result.parameter_code).first()
        if limit:
            return limit
        # 2. Fallback to the test definition, but only to a limit that covers the whole
        #    test (blank parameter code, or the test's own code). Never borrow a limit
        #    written for a different parameter of the same test: e.g. an SiO2 result must
        #    not be judged against the Al2O3 limit just because both are Chemical Analysis.
        test_definition = result.test_method.test_definition
        return base_qs.filter(test_definition=test_definition).filter(
            Q(parameter_code='') | Q(parameter_code__iexact=test_definition.code)
        ).first()

    @classmethod
    def evaluate_sample(cls, sample: Sample, spec_set: SpecificationSet) -> List[QAReview]:
        """
        Evaluates all latest results recorded for a sample against matching limits in spec_set.
        """
        results = Result.objects.filter(
            test_run__assignment__specimen__parent_sample=sample,
            is_latest=True,
        ).select_related('test_method__test_definition')

        reviews: List[QAReview] = []
        kept_ids = []
        for res in results:
            limit = cls.find_matching_limit(res, spec_set, sample)
            if not limit:
                continue
            eval_status, delta, notes = cls.evaluate_result(res, limit)
            review, _ = QAReview.objects.update_or_create(
                result=res,
                specification_limit=limit,
                defaults={
                    'evaluation_status': eval_status,
                    'delta_from_limit': delta,
                    'evaluation_notes': notes,
                },
            )
            reviews.append(review)
            kept_ids.append(review.id)

        # Remove evaluations from an earlier run of this same specification set that no
        # longer apply (e.g. a value that was matched to the wrong limit, or a result that
        # has since been superseded). Evaluations that already carry a deviation decision
        # are kept, so no QA decision is ever lost.
        QAReview.objects.filter(
            result__test_run__assignment__specimen__parent_sample=sample,
            specification_limit__specification_set=spec_set,
            deviation__isnull=True,
        ).exclude(id__in=kept_ids).delete()
        return reviews
