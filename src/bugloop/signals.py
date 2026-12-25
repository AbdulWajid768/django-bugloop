"""Signals for project code. All are sent after the change is committed."""

from django.dispatch import Signal

report_created = Signal()  # report
report_status_changed = Signal()  # report, old, new, actor (None for guests and automation)
reporter_replied = Signal()  # report, message
