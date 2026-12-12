"""Nested shutdown deadlines: outer supervisors must outlive the web drain."""
GOAL_DRAIN_TIMEOUT_SECONDS = 30.0
COMPONENT_STOP_TIMEOUT_SECONDS = 5.0
WEB_STOP_TIMEOUT_SECONDS = GOAL_DRAIN_TIMEOUT_SECONDS + 5.0
# Leave scheduling margin for the supervisor after the web drain.
SERVICE_STOP_TIMEOUT_SECONDS = WEB_STOP_TIMEOUT_SECONDS + 2 * COMPONENT_STOP_TIMEOUT_SECONDS + 5.0
