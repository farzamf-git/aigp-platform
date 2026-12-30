"""Dependency-light profile for local tests and small applications."""

from aigp.execution.orchestration.definitions.context import StepExecutionContext
from aigp.execution.orchestration.definitions.plan import OrchestrationPlan
from aigp.execution.orchestration.definitions.step import Step
from aigp.execution.orchestration.validation.topology import GraphValidator


class StandaloneProfile:
    """Validate topology but impose no enterprise integration requirements."""

    def validate_plan(self, plan: OrchestrationPlan) -> None:
        GraphValidator().validate(plan)

    def before_step(self, step: Step, context: StepExecutionContext | None) -> None:
        del step, context

    def after_step(self, step: Step, context: StepExecutionContext | None) -> None:
        del step, context

    def on_failure(
        self,
        step: Step,
        context: StepExecutionContext | None,
        failure_class: str,
    ) -> None:
        del step, context, failure_class
