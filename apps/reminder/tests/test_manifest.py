from __future__ import annotations

from apps.reminder.app.manifest import REMINDER_MANIFEST
from contracts.v1.canonical import digest


def test_manifest_identity() -> None:
    m = REMINDER_MANIFEST
    assert m.metadata.appId == "reminder"
    assert m.apiVersion == "governed-workspace.io/app-manifest/v1"


def test_manifest_declares_required_resource_types() -> None:
    ids = {r.id for r in REMINDER_MANIFEST.resourceTypes}
    assert {"reminder.policy/v1", "reminder/v1", "recipient-occurrence/v1"} <= ids


def test_evaluate_is_effect_free() -> None:
    cap = next(c for c in REMINDER_MANIFEST.capabilities if c.id == "reminder.evaluate/v1")
    assert cap.kind == "resource"
    assert cap.effectClass == "none"


def test_reconcile_is_a_state_action() -> None:
    cap = next(c for c in REMINDER_MANIFEST.capabilities if c.id == "reminder.reconcile/v1")
    assert cap.kind == "action"


def test_manifest_declares_governance_control_section() -> None:
    gc = REMINDER_MANIFEST.governanceControl
    assert gc["commandSchemaVersions"]
    assert gc["receiptSchemaVersions"]
    assert set(gc["operations"]) == {
        "withdraw_access",
        "apply_hold",
        "release_hold",
        "inventory_owned_copies",
        "purge_owned_copies",
    }


def test_manifest_digest_is_stable() -> None:
    a = digest(REMINDER_MANIFEST.model_dump(mode="json"))
    b = digest(REMINDER_MANIFEST.model_dump(mode="json"))
    assert a == b and a.startswith("sha256:")
