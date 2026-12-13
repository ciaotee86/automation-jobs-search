"""AI job analysis schemas, dynamic batcher, partial-batch processor, and deep analyzer."""

from backend.modules.analysis.batcher import DynamicBatcher, PlannedBatch
from backend.modules.analysis.deep_analyzer import (
    DEEP_ANALYSIS_PROMPT_VERSION,
    DEEP_ANALYSIS_SCHEMA_VERSION,
    DEEP_ANALYSIS_VERSION,
    DeepAnalysisOutput,
    DeepAnalysisResult,
    DeepAnalyzer,
    find_unapproved_commitment_violations,
)
from backend.modules.analysis.processor import (
    INITIAL_BATCH_ANALYSIS_VERSION,
    INITIAL_BATCH_PROMPT_VERSION,
    BatchAnalysisProcessor,
    BatchExecutionSummary,
    BatchProcessResult,
)
from backend.modules.analysis.schemas import (
    INPUT_SCHEMA_VERSION,
    MAX_BATCH_JOBS,
    OUTPUT_SCHEMA_VERSION,
    BudgetEstimate,
    CapabilityMatchItem,
    DurationEstimate,
    JobAnalysisInputEnvelope,
    JobAnalysisInputItem,
    JobAnalysisOutputEnvelope,
    JobAnalysisResultItem,
    RequiredSkillItem,
    RiskItem,
    compute_input_hash,
)

__all__ = [
    "BatchAnalysisProcessor",
    "BatchExecutionSummary",
    "BatchProcessResult",
    "BudgetEstimate",
    "CapabilityMatchItem",
    "DEEP_ANALYSIS_PROMPT_VERSION",
    "DEEP_ANALYSIS_SCHEMA_VERSION",
    "DEEP_ANALYSIS_VERSION",
    "DeepAnalysisOutput",
    "DeepAnalysisResult",
    "DeepAnalyzer",
    "DurationEstimate",
    "DynamicBatcher",
    "INITIAL_BATCH_ANALYSIS_VERSION",
    "INITIAL_BATCH_PROMPT_VERSION",
    "INPUT_SCHEMA_VERSION",
    "JobAnalysisInputEnvelope",
    "JobAnalysisInputItem",
    "JobAnalysisOutputEnvelope",
    "JobAnalysisResultItem",
    "MAX_BATCH_JOBS",
    "OUTPUT_SCHEMA_VERSION",
    "PlannedBatch",
    "RequiredSkillItem",
    "RiskItem",
    "compute_input_hash",
    "find_unapproved_commitment_violations",
]
