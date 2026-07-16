from __future__ import annotations

from contracts.v1 import canonical
from contracts.v1.identifiers import PersonReference, ResourceReference


def test_digest_is_key_order_independent() -> None:
    # RFC 8785 canonicalization must erase key order / whitespace differences.
    a = canonical.canonical_bytes({"b": 1, "a": 2, "c": [3, 4]})
    b = canonical.canonical_bytes({"c": [3, 4], "a": 2, "b": 1})
    assert a == b


def test_digest_is_stable_and_prefixed() -> None:
    d = canonical.digest({"subject": "tender_1", "event": "due_date"})
    assert d.startswith("sha256:")
    assert canonical.digest({"subject": "tender_1", "event": "due_date"}) == d


def test_digest_changes_on_value_change() -> None:
    assert canonical.digest({"a": 1}) != canonical.digest({"a": 2})


def test_resource_reference_roundtrip_preserves_digest() -> None:
    ref = ResourceReference(
        installation_id="install_01J",
        resource_type="erp.tender/v1",
        resource_id="tender_42",
    )
    payload = ref.model_dump(mode="json")
    d_before = canonical.digest(payload)

    restored = ResourceReference.model_validate(payload)
    d_after = canonical.digest(restored.model_dump(mode="json"))

    assert restored == ref
    assert d_before == d_after


def test_person_reference_defaults_to_contact_person_type() -> None:
    person = PersonReference(installation_id="install_01J", resource_id="person_7")
    assert person.resource_type == "contact.person/v1"
