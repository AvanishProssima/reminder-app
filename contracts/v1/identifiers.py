from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

#: Resource type identifying a Contact App Person (CONTEXT.md: "Person Reference").
PERSON_RESOURCE_TYPE = "contact.person/v1"


class ResourceReference(BaseModel):
    """A stable reference to an App-owned Resource without copying its ownership.

    Identifies App Installation, resource type, and App-assigned resource id only
    (CONTEXT.md: "Resource Reference"). Never carries provider data, phone numbers,
    or foreign keys into another owner's tables.
    """

    model_config = ConfigDict(frozen=True)

    installation_id: str = Field(..., description="Workspace App Installation id")
    resource_type: str = Field(..., description="Versioned resource type, e.g. erp.tender/v1")
    resource_id: str = Field(..., description="App-assigned resource identifier")


class PersonReference(ResourceReference):
    """A Resource Reference to a Person owned by the Contact App.

    Carries no channel address; address resolution is the Contact App's job, exposed
    only through short-lived Channel Address Grants (ADR 0029).
    """

    resource_type: str = Field(default=PERSON_RESOURCE_TYPE, description=PERSON_RESOURCE_TYPE)
