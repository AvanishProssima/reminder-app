"""Frozen-contract test doubles for the Apps this service talks to.

The Reminder App only ever sees its neighbours through ``contracts/v1``. These fakes
implement those same contracts so the workflow, adapters, and API can be exercised
without a Gateway, an ERP, or a WhatsApp provider. They are deliberately strict: each
one reproduces the behaviour the real App is specified to have, including idempotent
replay and the failure modes the workflow must survive. When the real Apps exist they
implement the same interfaces and these are deleted.
"""

from apps.reminder.test_support.fake_erp import FakeErp
from apps.reminder.test_support.fake_whatsapp import FakeWhatsApp

__all__ = ["FakeErp", "FakeWhatsApp"]
